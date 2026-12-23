"""空战战区摧毁后的残影与刷新倒计时（纯逻辑，不依赖 Qt）。

8111 不给战区血量和刷新时间，只能从 `/map_obj.json` 里战区图标的消失和出现推断：
连续几帧都找不到某个战区，就认为它被摧毁，在原位留残影并按任务模板的刷新时间倒计时。

刷新时间来自任务脚本 `bdt_bases_destroy_template`：被摧毁的战区写入 `bdt_respawn_time`，
任务每秒减 1。空战历史（Air RB）任务用默认 240 秒，部分街机空战任务改成 120 秒。
倒计时结束只代表「可以刷新」，新战区可能出现在别的位置，也可能因总数上限不再刷新。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

ZONE_KINDS = ("bombing_point", "defending_point")
DEFAULT_RESPAWN_SECONDS = 240.0
MATCH_TOLERANCE = 0.012       # 归一化坐标；同一战区每帧位置不变，这里只吸收取整误差
MISS_FRAMES = 2               # 连续缺失这么多帧才算摧毁，防止单帧抖动
MISS_SECONDS = 1.5            # 且缺失持续这么久
EXPIRE_GRACE = 120.0          # 倒计时结束后再保留这么久，仍没刷新就撤掉残影


@dataclass
class ZoneGhost:
    kind: str
    x: float
    y: float
    destroyed_at: float
    respawn_seconds: float

    def remaining(self, now: float) -> float:
        return self.destroyed_at + self.respawn_seconds - now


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

    def reset(self) -> None:
        self._seen.clear()
        self.ghosts.clear()

    def update(self, zones: list[tuple[str, float, float]], now: float) -> bool:
        """喂一帧实时战区 (kind, x, y)。返回残影列表是否变化。"""
        changed = False
        current = [(k, x, y) for k, x, y in zones if k in ZONE_KINDS]
        # 原位重新出现：撤掉残影
        returned: set[int] = set()
        for index, (kind, x, y) in enumerate(current):
            for ghost in list(self.ghosts):
                if ghost.kind == kind and _near(ghost.x, ghost.y, x, y):
                    self.ghosts.remove(ghost)
                    returned.add(index)
                    changed = True
        # 别处出现新战区：撤掉同类里倒计时已结束、最早被摧毁的一个残影
        for index, (kind, x, y) in enumerate(current):
            if index in returned or any(s.kind == kind and _near(s.x, s.y, x, y) for s in self._seen):
                continue
            due = sorted((g for g in self.ghosts if g.kind == kind and g.remaining(now) <= 0),
                         key=lambda g: g.destroyed_at)
            if due:
                self.ghosts.remove(due[0])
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
                                             self.respawn_seconds))
                changed = True
            else:
                keep.append(seen)
        self._seen = keep + [_Seen(k, x, y) for k, x, y in current]
        # 过期太久的残影撤掉
        for ghost in list(self.ghosts):
            if ghost.remaining(now) < -EXPIRE_GRACE:
                self.ghosts.remove(ghost)
                changed = True
        return changed


def countdown_text(remaining: float) -> str:
    if remaining <= 0:
        return "待刷新"
    seconds = int(math.ceil(remaining))
    return f"{seconds // 60}:{seconds % 60:02d}"
