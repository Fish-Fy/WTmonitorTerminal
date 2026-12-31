"""The two map views observed during the current battle."""
from dataclasses import dataclass, field, replace
from math import ceil, hypot, isfinite

from .mapinfo import MapInfo
from .mapobj import MapObj


MAP_MODES = {"follow": "跟随载具", "ground": "固定陆战地图", "air": "固定空战地图", "adaptive": "空地自适应"}
HUD_MAP = {0: "air", 1: "ground"}
LIVE_FRAME_SEC = 2.0


def map_geometry(info):
    if info is None or not info.valid:
        return None
    x, y_min = info.map_min
    x_max, y = info.map_max
    width, height = x_max - x, y - y_min
    if all(map(isfinite, (x, y, width, height))) and width > 0 and height > 0:
        return x, y, width, height
    return None


def task_crop_bounds(bounds):
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return None
    if not all(type(value) in (int, float) and isfinite(value) for value in bounds):
        return None
    left, top, right, bottom = bounds
    if 0 <= left < right <= 1 and 0 <= top < bottom <= 1:
        return left, top, right, bottom
    return None


def map_grid_bounds(info):
    """Return the 8111 grid rectangle in image coordinates, with Y increasing downwards."""
    geometry = map_geometry(info)
    if geometry is None:
        return None
    x, y, width, height = geometry
    grid_x, grid_y = info.grid_zero
    grid_width, grid_height = info.grid_size
    left = (grid_x - x) / width
    top = (y - grid_y) / height
    right = left + grid_width / width
    bottom = top + grid_height / height
    if not (all(map(isfinite, (left, top, right, bottom))) and left < right and top < bottom
            and left < 1 and right > 0 and top < 1 and bottom > 0):
        return None
    # Keep the requested view inside the texture. Grid lines retain their own
    # world origin, including partial cells when the view shifts at an edge.
    view_width, view_height = min(1.0, right - left), min(1.0, bottom - top)
    left = min(max(0.0, left), 1.0 - view_width)
    top = min(max(0.0, top), 1.0 - view_height)
    return left, top, left + view_width, top + view_height


@dataclass(frozen=True)
class FixedMapFrame:
    bounds: tuple[float, float, float, float]
    playable: tuple[float, float, float, float] | None = None
    first_column: int = 0
    first_row: int = 0


# These Conquest #1 layouts have rectangular 8111 bounds, but the game's HUD
# centers them in a square, as verified by matching terrain in the screenshots.
_SQUARE_CROP_BOUNDS = {
    "avg_container_port": (.485099, .281604, .705239, .721057),
    "avg_hurtgen": (.3454, .3701, .7814, .7008),
}


def fixed_map_frame(info, public_level=None):
    bounds = map_grid_bounds(info)
    if bounds is None:
        return None
    expected = _SQUARE_CROP_BOUNDS.get(public_level)
    if (expected is None or info.hud_type != 1
            or any(abs(step - 250) > 1e-3 or not isfinite(step) for step in info.grid_steps)
            or any(abs(actual - target) > .006 for actual, target in zip(bounds, expected))):
        return FixedMapFrame(bounds)

    left, top, right, bottom = bounds
    _, _, width, height = map_geometry(info)
    world_width, world_height = (right - left) * width, (bottom - top) * height
    side = max(world_width, world_height)
    pad_x = (side - world_width) / 2
    pad_y = (side - world_height) / 2
    is_port = public_level == "avg_container_port"
    if (is_port and not pad_x) or (not is_port and not pad_y):
        return FixedMapFrame(bounds)
    outer = (left - pad_x / width, top - pad_y / height,
             right + pad_x / width, bottom + pad_y / height)
    if min(outer) < 0 or max(outer) > 1:
        return FixedMapFrame(bounds)
    # Preserve the lattice and count the first partial cells as column 1 and row a.
    column = -ceil(pad_x / info.grid_steps[0])
    row = -ceil(pad_y / info.grid_steps[1])
    playable = bounds if is_port else None
    return FixedMapFrame(outer, playable, column, row)


def project_points(objects, source, target):
    """Project point objects via world bounds. Both maps have downwards image Y."""
    source_bounds, target_bounds = map_geometry(source), map_geometry(target)
    if source_bounds is None or target_bounds is None:
        return []
    sx, sy, sw, sh = source_bounds
    tx, ty, tw, th = target_bounds
    scale_x, scale_y = sw / tw, sh / th
    offset_x, offset_y = (sx - tx) / tw, (ty - sy) / th
    projected = []
    for obj in objects:
        if obj.x is None or obj.y is None:
            continue
        x, y = offset_x + obj.x * scale_x, offset_y + obj.y * scale_y
        dx, dy = obj.dx * scale_x, obj.dy * scale_y
        length = hypot(dx, dy)
        if length:
            dx, dy = dx / length, dy / length
        projected.append(replace(obj, x=x, y=y, dx=dx, dy=dy))
    return projected


@dataclass(eq=False)
class LiveMap:
    image: object
    scene: str
    info: MapInfo
    segments: tuple[MapObj, ...] = ()
    task: object = None
    player_trails: dict = field(default_factory=dict)
    public_level: str | None = None

    @property
    def kind(self):
        return HUD_MAP.get(self.info.hud_type)


class LiveMaps:
    def __init__(self):
        self.current = None
        self.by_kind = {}
        self.checked_objects = []
        self.checked_at = float("-inf")
        self.vehicle = None
        self.ground_battle = False

    def set_image(self, image, scene, info, public_level=None):
        if not scene or info is None or not info.valid:
            return
        if self.current is not None and (self.current.image is image and self.current.scene == scene
                and self.current.info == info and self.current.public_level == public_level):
            return
        entry = LiveMap(image, scene, info, public_level=public_level)
        if entry.kind == "ground":
            self.ground_battle = True
        previous = self.by_kind.get(entry.kind)
        if previous and previous.scene == scene and map_geometry(previous.info) == map_geometry(info):
            entry.segments = previous.segments
            entry.task = previous.task
            entry.player_trails = previous.player_trails
        self.current = entry
        # A pending map switch can briefly deliver the previous JPEG.
        other = next((item for kind, item in self.by_kind.items() if kind != entry.kind), None)
        previous_image = (other is not None and other.scene == scene
                          and map_geometry(other.info) != map_geometry(info))
        if entry.kind and not previous_image:
            self.by_kind[entry.kind] = entry
        self.checked_objects = []
        self.checked_at = float("-inf")

    def select(self, mode, vehicle):
        if mode in ("follow", "adaptive"):
            return self.by_kind.get(vehicle, self.by_kind.get(self.vehicle, self.current))
        return self.by_kind.get(mode)

    def adaptive_ground(self, mode, target, vehicle, roster):
        if (mode != "adaptive" or target is None or target.kind != "air"
                or vehicle not in ("air", "unknown") or self.vehicle != "air"):
            return None
        # 两套本局 HUD 是陆战证据。难度沿用分房判定，手动更正优先。
        mode_hint = roster.mode_override or ("ground_ab" if roster.arcade else "ground_rb")
        if mode_hint != "ground_rb":
            return None
        ground = self.by_kind.get("ground")
        if (ground and target.public_level and ground.public_level
                and target.public_level != ground.public_level):
            return None
        return ground

    def observe(self, objects, checked, now):
        if checked and not self.ground_battle:
            self.ground_battle = any(obj.type == "respawn_base_tank" for obj in objects)
        if self.current is None:
            return
        if checked and objects:
            self.current.segments = tuple(obj for obj in objects if obj.is_segment)
        if checked or not objects:
            self.checked_objects = objects
            self.checked_at = now

    def projected(self, target, now, max_age):
        if (self.current is None or target is None or now - self.checked_at > max_age
                or not self.checked_objects or map_geometry(self.current.info) is None
                or map_geometry(target.info) is None):
            return None
        points = project_points(self.checked_objects, self.current.info, target.info)
        return [*target.segments, *(obj for obj in points if 0 <= obj.x <= 1 and 0 <= obj.y <= 1)]

    def rebind(self, mapping):
        for entry in set(self.by_kind.values()) | ({self.current} if self.current else set()):
            entry.scene = mapping.get(entry.scene, entry.scene)
