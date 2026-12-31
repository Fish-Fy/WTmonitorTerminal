"""Display ordinary engagement polygons that form a fan at a sniper marker.

WT share codes regenerate IDs. Recognize the geometry instead of relying on
private names, replay files, labels or notes.
"""
import math
from collections import defaultdict

from .areas import Area, PRECISION

STEPS = 8


def sector(center, bearing, width, radius, area_id=None):
    """One anchor and nine arc vertices, with no special file or share-code type."""
    x, y = center
    rays = [(math.cos(a), math.sin(a)) for a in
            (bearing + width * (i / STEPS - .5) for i in range(STEPS + 1))]
    for dx, dy in rays:
        for origin, delta in ((x, dx), (y, dy)):
            if delta > 0:
                radius = min(radius, (1 - origin) / delta)
            elif delta < 0:
                radius = min(radius, -origin / delta)
    vertices = [(x, y)] + [(max(0, min(1, x + dx * radius)), max(0, min(1, y + dy * radius)))
                            for dx, dy in rays]
    return Area.new('engage', 'polygon', vertices, area_id=area_id)


def _fan(area):
    if area.type != 'engage' or area.shape != 'polygon' or len(area.geometry) != STEPS + 2:
        return False
    origin, *arc = area.geometry
    radii = [math.dist(origin, point) for point in arc]
    chords = [math.dist(a, b) for a, b in zip(arc, arc[1:])]
    # Coordinates in the existing format have four decimal places.
    return (max(radii)-min(radii) < 3/PRECISION and max(chords)-min(chords) < 3/PRECISION
            and max(chords) <= .391 * max(radii) + 3/PRECISION)


def linked_sectors(scheme):
    if not scheme or not scheme.areas:
        return {}
    positions = defaultdict(list)
    for marker in scheme.markers:
        if marker.type == 'sniper':
            positions[round(marker.cx*PRECISION), round(marker.cy*PRECISION)].append(marker.id)
    result = {}
    for area in scheme.areas:
        if _fan(area):
            x, y = area.geometry[0]
            owners = positions.get((round(x*PRECISION), round(y*PRECISION)))
            if owners:
                result[owners.pop(0)] = area
    return result


def sector_parameters(area):
    first, *arc = area.geometry
    mid = arc[STEPS//2]
    bearing = math.atan2(mid[1]-first[1], mid[0]-first[0])
    radius = math.dist(first, mid)
    start = math.atan2(arc[0][1]-first[1], arc[0][0]-first[0])
    end = math.atan2(arc[-1][1]-first[1], arc[-1][0]-first[0])
    width = min(math.pi, (end-start) % math.tau)
    return bearing, width, radius


def relocate(area, marker):
    bearing, width, radius = sector_parameters(area)
    return sector((marker.cx, marker.cy), bearing, width, radius, area.id)
