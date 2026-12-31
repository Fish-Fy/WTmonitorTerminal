"""Identify task layouts from positions, without relying on faction or zone ownership."""
from dataclasses import dataclass, field
from math import hypot, isfinite

from .live_maps import task_crop_bounds
from .air_missions import mission_mode
from .mapobj import parse_map_objects
from .spawn_detection import MODES, layout_areas, layout_spawn_groups


TASK_MODES = {"realistic": "历史", "arcade": "街机", "hardcore": "全真"}
_SHARED_PLAY = ("战区控制", "战区争夺", "战区攻陷")
_OTHER_PLAY = ("战区防御", "护航行动", "对空防御", "战区推进", "战线推进")


def layout_modes(layout) -> set[str]:
    """Classify the briefings while keeping distinct difficulty layouts selectable."""
    if mode := mission_mode(layout.get("source")):
        return {mode}
    title, *tags = (layout.get("name") or "").split(" · ")
    play = title.partition("】")[0]
    if any(name in play for name in _OTHER_PLAY):
        return {"other"}
    difficulty = layout.get("difficulty") or str(layout.get("id", "")).rpartition("/")[2]
    if difficulty in TASK_MODES:
        return {difficulty}
    for mode, label in TASK_MODES.items():
        if label in tags:
            return {mode}
    if "通用" in tags or title == "通用" or any(name in play for name in _SHARED_PLAY):
        return set(TASK_MODES)
    return {"other"}


@dataclass
class TaskLayout:
    id: str
    name: str
    zones: set[tuple[str, float, float]]
    spawns: set[tuple[str, float, float]]
    ids: set[str]
    modes: set[str] = field(default_factory=set, compare=False)
    spawn_areas: tuple = field(default=(), compare=False)
    spawn_by_mode: dict[str, tuple] = field(default_factory=dict, compare=False)
    spawn_bounds: tuple | None = field(default=None, compare=False)
    slot_groups: set[tuple] = field(default_factory=set, compare=False, repr=False)
    source: str = field(default="", compare=False, repr=False)


def _points(objects):
    zones, spawns = set(), set()
    for obj in objects:
        if obj.x is None or obj.y is None or not (isfinite(obj.x) and isfinite(obj.y)):
            continue
        if not (0 <= obj.x <= 1 and 0 <= obj.y <= 1):
            continue
        if obj.type == "capture_zone" or obj.icon == "capture_zone":
            zones.add(("zone", obj.x, obj.y))
        elif obj.type.startswith("respawn_base"):
            spawns.add((obj.type, obj.x, obj.y))
    return zones, spawns


def _contains(points, expected, tolerance):
    """Match distinct positions, rejecting near ties instead of reusing one point."""
    used = set()
    for kind, x, y in expected:
        hits = [point for point in points if point[0] == kind
                and hypot(x - point[1], y - point[2]) <= tolerance]
        if len(hits) != 1 or hits[0] in used:
            return False
        used.add(hits[0])
    return True


def _dense_tank_match(spawns, task):
    """Some maps return individual slots for each of two briefing spawn points."""
    if len(task.spawns) != 2 or any(kind != "respawn_base_tank" for kind, _, _ in task.spawns):
        return False
    # _points already deduplicates slots. Require two well-supported, disjoint groups.
    groups = {point: [] for point in task.spawns}
    for kind, x, y in spawns:
        if kind != "respawn_base_tank":
            continue
        distances = [(point, hypot(x - point[1], y - point[2])) for point in groups]
        hits = [(point, distance) for point, distance in distances if distance <= .04]
        if len(hits) != 1:
            return False
        point, distance = hits[0]
        groups[point].append(distance)
    return all(len(group) >= 3 and min(group) <= .012 for group in groups.values())


def _bounds_scale(bounds):
    valid = task_crop_bounds(bounds)
    if not valid:
        return None
    x0, y0, x1, y1 = valid
    return max(x1 - x0, y1 - y0)


def _scaled_groups_match(points, anchors, scale, *, slots=False):
    """Assign every tank marker to its unambiguous nearest anchor and verify support."""
    if len(points) < 6 * len(anchors):
        return False
    if slots and len(points) != sum(group[2] for group in anchors):
        return False
    limit = min(.08, .11 * scale)
    near = min(.025, .04 * scale)
    groups = [[] for _ in anchors]
    for x, y in points:
        ranked = sorted((hypot(x - anchor[0], y - anchor[1]), index)
                        for index, anchor in enumerate(anchors))
        nearest, index = ranked[0]
        runner_up = ranked[1][0]
        if nearest > limit or nearest >= runner_up * .75:
            return False
        groups[index].append((x, y) if slots else nearest)
    if slots:
        # Saved map markers are rounded to five decimal places. Both the exact
        # slot counts and each centroid must agree with the mission template.
        for group, (cx, cy, count) in zip(groups, anchors):
            if len(group) != count or count < 6:
                return False
            x, y = (sum(axis) / count for axis in zip(*group))
            if hypot(x - cx, y - cy) > .000025:
                return False
        return True
    return all(len(group) >= 6 and min(group) <= near for group in groups)


def _scaled_tank_match(zones, spawns, layouts):
    points = [(x, y) for kind, x, y in spawns if kind == "respawn_base_tank"]
    if not zones or len(points) < 12:
        return None
    candidates = {}
    for task in layouts:
        if task is not None:
            candidates[task.id] = task
    matches = []
    for task in candidates.values():
        scale = _bounds_scale(task.spawn_bounds)
        if len(task.zones) != len(zones):
            continue
        if not _contains(zones, task.zones, min(.015, .025 * (scale or 1))):
            continue
        if any(_scaled_groups_match(points, groups, scale or 1, slots=True)
               for groups in task.slot_groups if len(groups) in (2, 4)):
            matches.append(task)
            continue
        if scale is None:
            continue
        anchors = [(x, y) for kind, x, y in task.spawns if kind == "respawn_base_tank"]
        if len(anchors) in (2, 4) and _scaled_groups_match(points, anchors, scale):
            matches.append(task)
    return matches[0] if len(matches) == 1 else None


def _default_spawn_areas(task):
    """Keep mode intersections unless full arcade/realistic areas match tank slots."""
    arcade = tuple(task.spawn_by_mode.get("arcade", ()))
    realistic = task.spawn_by_mode.get("realistic", ())
    hardcore = task.spawn_by_mode.get("hardcore", ())
    full = set(arcade)
    markers = sum(kind == "respawn_base_tank" for kind, _, _ in task.spawns)
    if (full and full == set(realistic) and hardcore
            and set(hardcore) < full and markers == len(full)):
        return arcade
    samples = tuple(task.spawn_by_mode.values())
    if not samples:
        return ()
    return tuple(area for area in samples[0] if all(area in s for s in samples[1:]))


def prepare(layouts, public_image=None):
    """Equivalent difficulty variants of the same mission share one scheme scope."""
    by_index = [None] * len(layouts)
    groups = {}
    rows = [(i, layout) for i, layout in enumerate(layouts) if isinstance(layout, dict)]
    for index, layout in sorted(rows, key=lambda item: str(item[1].get("id", ""))):
        key = str(layout.get("id", ""))
        if not key:
            continue
        mission = (layout.get("source"), key.rsplit("/", 1)[0])
        spawn_bounds = task_crop_bounds(layout.get("crop_bounds"))
        zones, spawns = _points(parse_map_objects(layout.get("objects", [])))
        variants = groups.setdefault(mission, [])
        task = next((task for task in variants
                     if len(zones) == len(task.zones) and len(spawns) == len(task.spawns)
                     and _contains(zones, task.zones, .002)
                     and _contains(spawns, task.spawns, .002)), None)
        if task is None:
            task = TaskLayout(key, layout.get("name") or key, zones, spawns, {key},
                              spawn_bounds=spawn_bounds, source=str(layout.get("source") or ""))
            variants.append(task)
        else:
            task.ids.add(key)
            if not task.source:
                task.source = str(layout.get("source") or "")
            if task.spawn_bounds != spawn_bounds:
                task.spawn_bounds = None
            if layout.get("difficulty") == "realistic":
                task.name = layout.get("name") or task.name
        if public_image:
            slots = layout_spawn_groups(public_image, layout)
            if slots:
                task.slot_groups.add(slots)
            difficulty = layout.get("difficulty")
            for mode in (difficulty,) if difficulty in MODES else MODES:
                areas = layout_areas(public_image, layout, mode)
                existing = task.spawn_by_mode.get(mode, areas)
                task.spawn_by_mode[mode] = tuple(area for area in existing if area in areas)
        task.modes.update(layout_modes(layout))
        by_index[index] = task
    for variants in groups.values():
        for task in variants:
            task.spawn_areas = _default_spawn_areas(task)
    return by_index


def recognize(objects, layouts):
    """Require a unique layout. For sparse or ambiguous zones, verify spawn positions too."""
    zones, spawns = _points(objects)
    candidates = {task.id: task for task in layouts if task is not None
                  and len(task.zones) == len(zones) and _contains(zones, task.zones, .008)}
    if len(zones) >= 2 and len(candidates) == 1:
        return next(iter(candidates.values()))
    matches = [task for task in candidates.values()
               if len({(x, y) for _, x, y in task.spawns}) >= 2
               and _contains(spawns, task.spawns, .012)]
    if matches:
        return matches[0] if len(matches) == 1 else None
    if len(zones) == 1 and len(candidates) == 1:
        task = next(iter(candidates.values()))
        if _dense_tank_match(spawns, task):
            return task
    return _scaled_tank_match(zones, spawns, layouts)
