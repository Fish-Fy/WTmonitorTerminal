"""按载具 BR 判断本局的班长 / 壮丁：只看 BR，按局计算，不写入磁盘。

- 每个玩家取他本局用过的载具里最高的 BR（阵容 BR 由最高的载具决定）。
- 本局最高 BR 取所有已识别玩家 BR 的最大值。只有在播报里出现过的玩家才算得进来，
  所以开局时偏低，随着名单补全会上升。
- 比本局最高 BR 低不到 LEADER_MAX_GAP（0.5，即一档以内）算班长，低得更多算壮丁。
- 播报里的短名可能对应多个型号（见 tools/build_br_index.py）：按最低和最高 BR 各判一次，
  两头结果一致才下结论，否则记为未知。
- BR 一律按历史（RB）计算；街机的 BR 可能不同。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from ._br_index import BR, BR_RANGE
from .hudmsg import clean_text

LEADER_MAX_GAP = 0.5
LEADER = "班长"
CONSCRIPT = "壮丁"
UNKNOWN = "未知"
TIER_LABELS = (LEADER, CONSCRIPT, UNKNOWN)


@dataclass(frozen=True)
class SquadTier:
    label: str
    br: tuple[float, float] | None = None     # 该玩家的 BR（最低, 最高）；确定时两者相同
    top: float | None = None                  # 计算时的本局最高 BR


def _key(vehicle: str | None) -> str:
    return " ".join(clean_text(vehicle or "").split()).casefold()


def vehicle_br(vehicle: str | None) -> tuple[float, float] | None:
    key = _key(vehicle)
    if key in BR:
        value = BR[key]
        return value, value
    return BR_RANGE.get(key)


def player_br(vehicles: Iterable[str]) -> tuple[float, float] | None:
    known = [br for br in map(vehicle_br, vehicles) if br]
    if not known:
        return None
    return max(low for low, _high in known), max(high for _low, high in known)


def tier_for_gap(gap: float) -> str:
    return LEADER if round(gap, 2) < LEADER_MAX_GAP else CONSCRIPT


def classify_brs(brs: dict[str, tuple[float, float] | None]) -> tuple[dict[str, SquadTier], float | None]:
    """{玩家: (最低, 最高) 或 None} → ({玩家: SquadTier}, 本局最高 BR)。"""
    lows = [br[0] for br in brs.values() if br]
    top = max(lows) if lows else None
    tiers: dict[str, SquadTier] = {}
    for name, br in brs.items():
        if br is None or top is None:
            tiers[name] = SquadTier(UNKNOWN, br, top)
            continue
        low, high = br
        worst, best = tier_for_gap(top - low), tier_for_gap(top - high)
        tiers[name] = SquadTier(worst if worst == best else UNKNOWN, br, top)
    return tiers, top


def classify_roster(roster) -> tuple[dict[str, SquadTier], float | None]:
    """按本局名单（src/agent/roster.Roster）计算每个玩家的班长 / 壮丁。"""
    names = roster.display_names()
    return classify_brs({name: player_br(roster.used_vehicles(name)) for name in names})


def side_counts(roster) -> tuple[dict[str, Counter], float | None]:
    """{"friend"/"enemy"/"unknown": Counter(班长/壮丁/未知)}；本人算在 friend 里。"""
    tiers, top = classify_roster(roster)
    counts: dict[str, Counter] = {"friend": Counter(), "enemy": Counter(), "unknown": Counter()}
    for name, tier in tiers.items():
        side = roster.side_of(name)
        side = "friend" if side == "me" else side
        counts.setdefault(side, Counter())[tier.label] += 1
    return counts, top


def format_br(br: tuple[float, float] | None) -> str:
    if br is None:
        return "?"
    low, high = br
    return f"{low:.1f}" if low == high else f"{low:.1f}–{high:.1f}"
