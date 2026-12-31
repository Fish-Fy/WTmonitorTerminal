"""Geometry for SPI guides in map coordinates."""
from math import atan2, degrees, hypot, isfinite

from .mapobj import MapObj

Point = tuple[float, float]
COURSE_TOLERANCE_DEG = 1.0
RUNWAY_EXTENSION_METRES = 20_000.0


def course_error(movement: Point, target_delta: Point) -> float | None:
    """Return the angle between the flight track and the line to the marker."""
    if movement == (0, 0) or target_delta == (0, 0):
        return None
    dx, dy = movement
    tx, ty = target_delta
    return degrees(atan2(abs(dx * ty - dy * tx), dx * tx + dy * ty))


def course_aligned(movement: Point, position: Point, target: Point) -> bool:
    """Whether the course points at the target, forward, within 1° (map pixels)."""
    if movement == (0, 0):
        return False
    dx, dy = movement
    tx, ty = target[0] - position[0], target[1] - position[1]
    if dx * tx + dy * ty <= 0:
        return False
    error = degrees(atan2(abs(dx * ty - dy * tx), dx * tx + dy * ty))
    return error <= COURSE_TOLERANCE_DEG + 1e-9


def nearest_runway(target: Point, runways: list[MapObj], width: float, height: float,
                   *, hit_radius: float | None = None) -> tuple[Point, Point, Point] | None:
    """Return friendly runway endpoints and the closest point on the segment in scene pixels."""
    short_side = min(width, height)
    best_distance = float('inf')
    best = None
    for runway in runways:
        if runway.type != 'airfield' or runway.side != 'friend' or not runway.is_segment:
            continue
        endpoints = (runway.sx, runway.sy, runway.ex, runway.ey)
        if any(value is None or not isfinite(value) for value in endpoints):
            continue
        start = (runway.sx * width, runway.sy * height)
        end = (runway.ex * width, runway.ey * height)
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = hypot(dx, dy)
        if not isfinite(length) or length <= 0:
            continue
        ux, uy = dx / length, dy / length
        tx, ty = target[0] - start[0], target[1] - start[1]
        along = max(0.0, min(length, tx * ux + ty * uy))
        distance = hypot(tx - along * ux, ty - along * uy)
        radius = min(length * .75, short_side * .035) if hit_radius is None else hit_radius
        if distance <= radius and distance < best_distance:
            best_distance = distance
            best = start, end, (start[0] + along * ux, start[1] + along * uy)
    return best


def runway_approach(player: Point, target: Point, runways: list[MapObj],
                    width: float, height: float, *,
                    metres_per_pixel: Point | None = None,
                    hit_radius: float | None = None) -> tuple[Point, Point] | None:
    """Return the nearest friendly runway's visible outward extension, in scene pixels."""
    match = nearest_runway(target, runways, width, height, hit_radius=hit_radius)
    if match is None:
        return None

    start, end, _ = match
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = hypot(dx, dy)
    direction = (dx / length, dy / length)
    mx, my = metres_per_pixel or (1.0, 1.0)
    threshold = min((start, end), key=lambda p: (
        hypot((p[0] - player[0]) * mx, (p[1] - player[1]) * my), p))
    if threshold == start:
        direction = (-direction[0], -direction[1])
    extension = min(length * 5, min(width, height) * .18)
    if metres_per_pixel is not None:
        extension = RUNWAY_EXTENSION_METRES / hypot(direction[0] * mx, direction[1] * my)
    return _clip_extension(threshold, direction, extension, width, height)


def approach_waypoint(player: Point, approach: tuple[Point, Point],
                      metres_per_pixel: Point | None = None) -> Point | None:
    """先飞到可见延长线外端。已进入进场走廊时直指入口，滑跑时停止引导。"""
    threshold, outer = approach
    mx, my = metres_per_pixel or (1.0, 1.0)
    dx, dy = (outer[0] - threshold[0]) * mx, (outer[1] - threshold[1]) * my
    length = hypot(dx, dy)
    if length <= 1e-6:
        return None
    px, py = (player[0] - threshold[0]) * mx, (player[1] - threshold[1]) * my
    along = (px * dx + py * dy) / length
    lateral = abs(px * dy - py * dx) / length
    # 按实际可见长度取比例，兼容地图边缘裁短和没有米制标定的底图。
    if along <= 0 and lateral <= length * .01:
        return None
    near_outer = hypot(along - length, lateral) <= length * .05
    established = 0 < along < length and lateral <= max(length * .05, along * .12)
    return threshold if near_outer or established else outer


def _clip_extension(start: Point, direction: Point, length: float,
                    width: float, height: float) -> tuple[Point, Point] | None:
    """Intersect the finite extension with the image rectangle."""
    first, last = 0.0, length
    for origin, step, bound in zip(start, direction, (width, height)):
        if step == 0:
            if not 0 <= origin <= bound:
                return None
            continue
        a, b = sorted((-origin / step, (bound - origin) / step))
        first, last = max(first, a), min(last, b)
    if last - first <= 1e-6:
        return None
    return ((start[0] + first * direction[0], start[1] + first * direction[1]),
            (start[0] + last * direction[0], start[1] + last * direction[1]))
