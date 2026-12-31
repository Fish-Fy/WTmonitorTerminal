"""陆战空中视角。所有距离按两张完整底图的世界坐标计算，图内 Y 向下。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import exp, hypot, isfinite, sqrt

from .live_maps import map_geometry


def _smooth(x):
    x = min(1., max(0., x))
    return x * x * (3. - 2. * x)


@dataclass(frozen=True)
class Camera:
    x: float = .5
    y: float = .5
    zoom: float = 1.
    opacity: float = 0.


@dataclass(frozen=True)
class GroundFrame:
    # 陆图在空图上的归一化外框，空图的实际宽高用米表示。
    left: float
    top: float
    width: float
    height: float
    metres_x: float
    metres_y: float

    @classmethod
    def between(cls, air, ground):
        a, g = map_geometry(air), map_geometry(ground)
        if not a or not g or air.hud_type != 0 or ground.hud_type != 1:
            return None
        x, y, w, h = a
        gx, gy, gw, gh = g
        left, top = (gx - x) / w, (y - gy) / h
        if not (0 <= left < left + gw / w <= 1 and 0 <= top < top + gh / h <= 1
                and max(gw / w, gh / h) < .868):
            return None
        return cls(left, top, gw / w, gh / h, w, h)

    def distance(self, x, y):
        return hypot(max(0., self.left - x, x - self.left - self.width) * self.metres_x,
                     max(0., self.top - y, y - self.top - self.height) * self.metres_y)

    def camera(self, x, y, speed, leaving):
        # 悬停/滑行时保留小段缓冲，避免在图边把缩放压缩到几米内。
        reach = max(500., speed * (21 if leaving else 18))
        q = 1. - _smooth(self.distance(x, y) / reach) ** .76
        if q <= 0:
            return Camera()
        zoom = (.868 / max(self.width, self.height)) ** q

        def center(mid, player, metres):
            base = mid + (.5 - mid) * (1 - q) ** 3
            delta = player - base
            excess = abs(delta) - .432 / zoom
            pad = min(160 / metres, .045 / zoom)
            shift = (0. if excess <= -pad else excess if excess >= pad
                     else (excess + pad) ** 2 / (4 * pad))
            return min(1 - .5 / zoom, max(.5 / zoom, base + (shift if delta > 0 else -shift)))

        return Camera(center(self.left + self.width / 2, x, self.metres_x),
                      center(self.top + self.height / 2, y, self.metres_y),
                      zoom, _smooth((q - .015) / .47))


def horizontal_speed(state):
    """只有位置样本还不足时才用真空速的水平分量估算。"""
    if not state or not state.valid or state.tas_kmh is None:
        return None
    tas, vy = state.tas_kmh / 3.6, state.vy_ms or 0.
    if not (0 <= tas <= 1200 and isfinite(vy) and abs(vy) <= tas):
        return None
    return sqrt(tas * tas - vy * vy)


class Approach:
    def __init__(self, frame):
        self.frame = frame
        self.samples = deque(maxlen=24)
        self.speed = None
        self.leaving = False

    def observe(self, x, y, now, state=None):
        f = self.frame
        px, py, d = x * f.metres_x, y * f.metres_y, f.distance(x, y)
        samples = self.samples
        if samples:
            at, last_x, last_y, _ = samples[-1]
            dt = now - at
            if dt <= 0:
                return f.camera(x, y, self.speed or 0., self.leaving)
            if dt > 1.25 or hypot(px - last_x, py - last_y) > 1200 * dt + 100:
                samples.clear()
                self.speed, self.leaving = None, False
        while len(samples) > 1 and now - samples[1][0] >= .55:
            samples.popleft()
        if samples and now - samples[0][0] >= .25:
            start, sx, sy, prior_distance = samples[0]
            speed = hypot(px - sx, py - sy) / (now - start)
            if speed <= 1200:
                weight = 1 - exp(-dt / .65)
                self.speed = speed if self.speed is None else self.speed + weight * (speed - self.speed)
            if abs(d - prior_distance) > 4:
                self.leaving = d > prior_distance
        elif self.speed is None:
            self.speed = horizontal_speed(state)
        samples.append((now, px, py, d))
        return f.camera(x, y, self.speed or 0., self.leaving)


def friendly_airport(objects, player, frame):
    """返回最近友方跑道中心及其水平距离。"""
    best = None
    for obj in objects:
        if obj.type != "airfield" or not obj.is_segment or obj.side != "friend":
            continue
        if not all(v is not None and isfinite(v) for v in (obj.sx, obj.sy, obj.ex, obj.ey)):
            continue
        x, y = (obj.sx + obj.ex) / 2, (obj.sy + obj.ey) / 2
        if not (0 <= x <= 1 and 0 <= y <= 1) or (obj.sx, obj.sy) == (obj.ex, obj.ey):
            continue
        distance = hypot((x - player.x) * frame.metres_x, (y - player.y) * frame.metres_y)
        if best is None or distance < best[2]:
            best = x, y, distance
    return best
