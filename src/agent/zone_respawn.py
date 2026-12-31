"""空战战区摧毁后的残影与刷新倒计时（纯逻辑，不依赖 Qt）。

8111 不给战区血量和刷新时间，只能从 `/map_obj.json` 里战区图标的消失和出现推断：
连续几帧都找不到某个战区，就认为它被摧毁，在原位留残影并估算下次补刷。

`bdt_respawn_time=240` 是任务循环计数。恢复循环还要逐个检查槽位，生成也有独立检查。
按本机空历回放中同一方首次 destroy → spawn 的实际间隔估算。后续补刷可能成批、
换位置或受上限影响，归零后只显示超出估算的时长，实际刷新以实时图标为准。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

ZONE_KINDS = ("bombing_point", "defending_point")
# 2026-12 本机回放：常规 BfD 9 个阵营样本中位数 262.695s，BfD EC 仅 2 个样本约 267.4s。
DEFAULT_RESPAWN_SECONDS = 263.0
EC_RESPAWN_SECONDS = 267.0
ARCADE_AIR_RESPAWN_SECONDS = 120.0
MATCH_TOLERANCE = 0.012       # 归一化坐标；同一战区每帧位置不变，这里只吸收取整误差
MISS_FRAMES = 2               # 连续缺失这么多帧才算摧毁，防止单帧抖动
MISS_SECONDS = 1.5            # 且缺失持续这么久
EARLY_REFRESH_GRACE = 2.0     # 新同类战区别处出现时允许提前约 2 秒算刷新
BURST_SECONDS = 8.0           # 实测同侧连刷间隔约 3–6 秒
FOLLOW_UP_EARLY = 35.0        # 连刷样本较中心值最多提前约 32 秒
FOLLOW_UP_LATE = 20.0         # 四区常见后续偏差上沿约 19 秒，五区约 30 秒
EC_FOLLOW_UP_LATE = 30.0
EXPIRE_GRACE = 35.0           # 超出估算后不长期占图，撤销不等于刷新
_ARCADE_AIR_RE = re.compile(r"(?:^|/)planes/arcade/aconq(?:[^a-z0-9]|$)")
_EC_RE = re.compile(r"(?:^|/)planes/historical/bfd_ec(?:/|$)")


def respawn_seconds_for_source(source: str | None) -> float:
    """只从任务路径识别特殊模式。"""
    if not isinstance(source, str) or not source.strip():
        return DEFAULT_RESPAWN_SECONDS
    path = source.replace("\\", "/").casefold()
    if _ARCADE_AIR_RE.search(path):
        return ARCADE_AIR_RESPAWN_SECONDS
    return EC_RESPAWN_SECONDS if _EC_RE.search(path) else DEFAULT_RESPAWN_SECONDS


@dataclass
class ZoneGhost:
    kind: str
    x: float
    y: float
    destroyed_at: float
    respawn_seconds: float
    follow_up: bool = False

    def remaining(self, now: float) -> float:
        return self.destroyed_at + self.respawn_seconds - now

    def window(self) -> tuple[float, float]:
        """以摧毁为起点的经验区间。未校准的街机及自定义时长沿用原估计。"""
        seconds = self.respawn_seconds
        if not self.follow_up or seconds not in (DEFAULT_RESPAWN_SECONDS, EC_RESPAWN_SECONDS):
            return seconds, seconds
        late = EC_FOLLOW_UP_LATE if seconds == EC_RESPAWN_SECONDS else FOLLOW_UP_LATE
        return seconds - FOLLOW_UP_EARLY, seconds + late

    def label(self, now: float) -> str:
        low, high = self.window()
        elapsed = now - self.destroyed_at
        if low == high or elapsed >= high:
            return countdown_text(high - elapsed)
        if elapsed >= low:
            return "≤" + countdown_text(high - elapsed)
        return countdown_text(low - elapsed) + "–" + countdown_text(high - elapsed)


@dataclass
class _Seen:
    kind: str
    x: float
    y: float
    missing_frames: int = 0
    missing_since: float | None = None


def _near(a_x: float, a_y: float, b_x: float, b_y: float) -> bool:
    return math.hypot(a_x - b_x, a_y - b_y) <= MATCH_TOLERANCE


class ZoneRespawnTracker:
    def __init__(self, respawn_seconds: float = DEFAULT_RESPAWN_SECONDS):
        self.respawn_seconds = float(respawn_seconds)
        self._seen: list[_Seen] = []
        self.ghosts: list[ZoneGhost] = []
        self._last_refresh: dict[str, float] = {}
        self._lost: set[str] = set()
        self._peak: dict[str, int] = {}
        self._five_slots = False

    def reset(self) -> None:
        self._seen.clear()
        self.ghosts.clear()
        self._last_refresh.clear()
        self._lost.clear()
        self._peak.clear()
        self._five_slots = False

    def set_respawn_seconds(self, seconds: float) -> None:
        if self.respawn_seconds == seconds:
            return
        self.respawn_seconds = float(seconds)
        self._last_refresh.clear()
        for ghost in self.ghosts:
            ghost.respawn_seconds = self._estimate()

    def _estimate(self) -> float:
        # 8111 常缺任务路径。实测单方同时有五个战区时按五槽耗时估算，不覆盖街机。
        if self._five_slots and self.respawn_seconds == DEFAULT_RESPAWN_SECONDS:
            return EC_RESPAWN_SECONDS
        return self.respawn_seconds

    def _can_refresh(self, ghost: ZoneGhost, now: float) -> bool:
        if ghost.remaining(now) <= EARLY_REFRESH_GRACE:
            return True
        last = self._last_refresh.get(ghost.kind)
        return (ghost.respawn_seconds in (DEFAULT_RESPAWN_SECONDS, EC_RESPAWN_SECONDS)
                and last is not None and 0 <= now - last <= BURST_SECONDS
                and ghost.remaining(now) <= FOLLOW_UP_EARLY)

    def expire(self, now: float) -> bool:
        """撤掉倒计时结束且超过撤销宽限的残影；不把这一操作当成实时采样。"""
        changed = False
        for ghost in list(self.ghosts):
            if ghost.remaining(now) < -EXPIRE_GRACE:
                self.ghosts.remove(ghost)
                changed = True
        return changed

    def update(self, zones: list[tuple[str, float, float]], now: float) -> bool:
        """喂一帧实时战区 (kind, x, y)。返回残影列表是否变化。"""
        changed = self.expire(now)
        current = list(dict.fromkeys((k, x, y) for k, x, y in zones if k in ZONE_KINDS))
        counts = {kind: sum(k == kind for k, _, _ in current) for kind in ZONE_KINDS}
        for kind, count in counts.items():
            self._peak[kind] = max(self._peak.get(kind, 0), count)
        if not self._five_slots and max(counts.values()) >= 5:
            self._five_slots = True
            for ghost in self.ghosts:
                ghost.respawn_seconds = self._estimate()
        # 原位重新出现：撤掉残影
        returned: set[int] = set()
        for index, (kind, x, y) in enumerate(current):
            for ghost in list(self.ghosts):
                if ghost.kind == kind and _near(ghost.x, ghost.y, x, y):
                    if self._can_refresh(ghost, now):
                        self._last_refresh[kind] = now
                    self.ghosts.remove(ghost)
                    returned.add(index)
                    changed = True
        # 每个异地新点只抵消同侧最早的一个残影。已观察到补刷后短暂放宽同侧连刷容差。
        for index, (kind, x, y) in enumerate(current):
            if index in returned or any(s.kind == kind and _near(s.x, s.y, x, y) for s in self._seen):
                continue
            due = sorted((g for g in self.ghosts
                          if g.kind == kind and self._can_refresh(g, now)),
                         key=lambda g: g.destroyed_at)
            if due:
                self.ghosts.remove(due[0])
                self._last_refresh[kind] = now
                changed = True
        # 已知战区缺失计数；达到阈值就变成残影
        keep: list[_Seen] = []
        for seen in self._seen:
            if any(k == seen.kind and _near(seen.x, seen.y, x, y) for k, x, y in current):
                continue                                   # 本帧还在，下面重新登记
            seen.missing_frames += 1
            seen.missing_since = seen.missing_since if seen.missing_since is not None else now
            if seen.missing_frames >= MISS_FRAMES and now - seen.missing_since >= MISS_SECONDS:
                self.ghosts.append(ZoneGhost(seen.kind, seen.x, seen.y, seen.missing_since,
                                             self._estimate(), seen.kind in self._lost))
                self._lost.add(seen.kind)
                changed = True
            else:
                keep.append(seen)
        self._seen = keep + [_Seen(k, x, y) for k, x, y in current]
        # 服务器可在几秒内异地补足，甚至同帧换位。每侧残影最多只能占该侧的空缺。
        # 未见完整阵容时不能把进场时的一两个点当上限。五区任务不能在四点时判满。
        for kind, count in counts.items():
            capacity = self._peak[kind]
            if self._estimate() == EC_RESPAWN_SECONDS:
                capacity = max(5, capacity)
            elif capacity < 4:
                continue
            missing = capacity - count
            ghosts = sorted((g for g in self.ghosts if g.kind == kind), key=lambda g: g.destroyed_at)
            for ghost in ghosts[:max(0, len(ghosts) - missing)]:
                self.ghosts.remove(ghost)
                self._last_refresh[kind] = now
                changed = True
        return self.expire(now) or changed


def countdown_text(remaining: float) -> str:
    seconds = math.ceil(remaining)
    sign = "+" if seconds < 0 else ""
    minutes, seconds = divmod(abs(seconds), 60)
    return f"{sign}{minutes}:{seconds:02d}"
