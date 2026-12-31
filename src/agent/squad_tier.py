"""按载具 BR 判断本局的班长 / 壮丁：只看 BR，按局计算，不写入磁盘。

- 每个玩家取他本局用过的载具里最高的 BR（阵容 BR 由最高的载具决定）。
- 只有在播报里出现过的玩家才算得进来，所以开局时可能漏掉其他人；
  判定时逐人只看**其他玩家**的 BR 区间，避免把本人也算进对手上限。
- 对每个玩家：最差差距 = 其他人最高上界 - 本人下界，
  最好差距 = 其他人最高下界 - 本人上界，差距最小为 0。
- 差距小于 LEADER_MAX_GAP（0.5，即一档以内）算班长，否则算壮丁。
- 播报里的短名可能对应多个型号（见 tools/build_br_index.py）：按最好和最差各判一次，
  两头结果一致才下结论，否则记为未知。
- 分模式查表，陆战历史中的飞机优先使用陆战权重。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

from ._br_index import BR, BR_RANGE
from ._short_br import SHORT_BR
from .vehicle_names import vehicle_keys
from ._mode_br import HUD_BR, MODE_BR

MODES = {"air_rb": "空战历史", "ground_rb": "陆战历史", "air_ab": "空战街机", "ground_ab": "陆战街机"}
_COLUMNS = {mode: i for i, mode in enumerate(MODES)}

LEADER_MAX_GAP = 0.5
LEADER = "班长"
CONSCRIPT = "壮丁"
UNKNOWN = "未知"
TIER_LABELS = (LEADER, CONSCRIPT, UNKNOWN)


@dataclass(frozen=True)
class SquadTier:
    label: str
    br: tuple[float, float] | None = None     # 该玩家的 BR（最低, 最高）；确定时两者相同
    top: float | None = None                  # 计算时的本局最高 BR 下界


@lru_cache(maxsize=8192)
def mode_profile(vehicle, hud_lang=""):
    for key in vehicle_keys(vehicle):
        if key in MODE_BR:
            return HUD_BR.get((hud_lang, key), MODE_BR[key])
    return (None,) * 4


def vehicle_br(vehicle: str | None, hud_lang: str = "", mode: str = "") -> tuple[float, float] | None:
    if mode:
        value = mode_profile(vehicle, hud_lang)[_COLUMNS[mode]]
        return (value, value) if isinstance(value, (float, int)) else value
    for key in vehicle_keys(vehicle):
        if key in BR:
            value = BR[key]
            return value, value
        if key in BR_RANGE:
            return SHORT_BR.get((hud_lang, key), BR_RANGE[key])
    return None


def player_br(vehicles: Iterable[str], hud_lang: str = "", mode: str = "") -> tuple[float, float] | None:
    known = [br for v in vehicles if (br := vehicle_br(v, hud_lang, mode))]
    if not known:
        return None
    return max(low for low, _high in known), max(high for _low, high in known)


def tier_for_gap(gap: float) -> str:
    return LEADER if round(gap, 2) < LEADER_MAX_GAP else CONSCRIPT


def classify_brs(brs: dict[str, tuple[float, float] | None]) -> tuple[dict[str, SquadTier], float | None]:
    """{玩家: (最低, 最高) 或 None} → ({玩家: SquadTier}, 本局最高 BR 下界)。

    逐人比较时只看其他玩家的区间：其他玩家的最高上界决定最差情况，
    其他玩家的最高下界决定最好情况。只有本人一个已识别玩家时差距按 0 算。
    """
    known = {name: br for name, br in brs.items() if br}
    top = max((low for low, _high in known.values()), default=None)
    tiers: dict[str, SquadTier] = {}
    for name, br in brs.items():
        if br is None or top is None:
            tiers[name] = SquadTier(UNKNOWN, br, top)
            continue
        low, high = br
        others = [other for other_name, other in known.items() if other_name != name]
        if others:
            other_high = max(other[1] for other in others)
            other_low = max(other[0] for other in others)
            worst_gap = max(0.0, other_high - low)
            best_gap = max(0.0, other_low - high)
        else:
            worst_gap = best_gap = 0.0
        worst, best = tier_for_gap(worst_gap), tier_for_gap(best_gap)
        tiers[name] = SquadTier(worst if worst == best else UNKNOWN, br, top)
    return tiers, top


def classify_roster(roster) -> tuple[dict[str, SquadTier], float | None]:
    """按本局名单（src/agent/roster.Roster）计算每个玩家的班长 / 壮丁。"""
    names = roster.display_names()
    mode = roster.br_mode
    return classify_brs({name: player_br(roster.used_vehicles(name), roster.hud_lang, mode) for name in names})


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
