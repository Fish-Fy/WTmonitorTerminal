"""用 8111 现有战区的世界坐标和阵营识别任务布局。候选点仅供绘制。"""
from __future__ import annotations

from functools import lru_cache
from math import hypot, isfinite

from .live_maps import map_geometry
from .zone_respawn import ZONE_KINDS

TOLERANCE_M = 50


def _matches(layout, observed):
    return all(any(hypot(x - px, z - pz) <= TOLERANCE_M for px, pz in layout[side])
               for side, x, z in observed)


@lru_cache(maxsize=64)
def _identify(observed):
    from ._zone_index import LAYOUTS

    if len(observed) < 2:
        return None
    # 任务脚本的 t1 不一定是敌方。多套布局都匹配时仅取同侧共有坐标。
    from ._air_briefings import FIXED
    result = None
    for layout in LAYOUTS + FIXED:
        for oriented in (layout, layout[::-1]):
            if _matches(oriented, observed):
                if result is None:
                    result = oriented
                else:
                    result = tuple(tuple(p for p in a if p in b) for a, b in zip(result, oriented))
    return result


class ZoneCandidates:
    def __init__(self):
        self.reset()

    def reset(self):
        self._geometry = None
        self._layout = None

    def inactive(self, info, zones, ghosts):
        geometry = map_geometry(info)
        if geometry != self._geometry or not geometry:
            self.reset()
            self._geometry = geometry
        if not geometry:
            return []
        left, top, width, height = geometry
        observed = tuple(sorted({(ZONE_KINDS.index(k), round(left + x * width), round(top - y * height))
                                 for k, x, y in zones if k in ZONE_KINDS and isfinite(x) and isfinite(y)}))
        if not self._layout or not _matches(self._layout, observed):
            self._layout = _identify(observed)
        if not self._layout:
            return []
        occupied = [(x, z) for _, x, z in observed]
        occupied.extend((left + g.x * width, top - g.y * height) for g in ghosts)
        points = []
        for kind, team in zip(ZONE_KINDS, self._layout):
            for x, z in team:
                if any(hypot(x - px, z - pz) <= TOLERANCE_M for px, pz in occupied):
                    continue
                u, v = (x - left) / width, (top - z) / height
                if 0 <= u <= 1 and 0 <= v <= 1:
                    points.append((kind, u, v))
        return points
