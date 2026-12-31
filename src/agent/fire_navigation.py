"""Desktop navigation. Only live map samples advance automatic transitions."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from .zone_respawn import MISS_SECONDS

KINDS = {"zone": "轰炸战区", "enemy": "敌方机场", "friend": "友方机场"}
ATTACKS = {"zone": "轰炸战区", "enemy": "敌方机场", "zone_first": "优先轰炸战区",
           "enemy_first": "优先敌方机场", "last": "上次攻击类型"}
ORDERS = {"near": "距离最近", "far": "距离最远", "heading": "航向优先",
          "left": "从左到右", "right": "从右到左"}
HOMES = {"near": "最近友方机场", "far": "最远友方机场", "last": "上次友方机场",
         **{str(i): f"#{i}" for i in range(1, 10)}}
DEFAULT_KEYS = {"zone": "Alt+1", "enemy": "Alt+2", "friend": "Alt+3", "clear": "Alt+4"}
EXTRA_KEYS = {"previous": "上一个同类目标", "nearest": "重选最近同类目标",
              "cursor": "鼠标所在地图位置", "pause": "暂停或恢复自动切换"}
NUMBER_KEYS = {f"{kind}_{i}": (kind, i) for kind in KINDS for i in range(1, 10)}


@dataclass
class FirePrefs:
    cancel: bool = False
    cancel_km: float = 1.0
    return_home: bool = False
    home: str = "near"
    outbound: bool = False
    arrival_km: float = 0.5
    attack: str = "zone"
    order: str = "near"
    replace: bool = False
    manual_return: bool = False
    hotkeys: bool = False
    numbers: bool = False
    keys: dict = field(default_factory=lambda: DEFAULT_KEYS.copy())

    def dump(self):
        return asdict(self)

    @classmethod
    def load(cls, raw):
        p = cls()
        if not isinstance(raw, dict):
            return p
        for name, default in vars(p).items():
            value = raw.get(name)
            if isinstance(default, bool) and isinstance(value, bool):
                setattr(p, name, value)
            if isinstance(default, float) and type(value) in (int, float) and 0.1 <= value <= 50:
                setattr(p, name, float(value))
        for name, choices in (("attack", ATTACKS), ("order", ORDERS), ("home", HOMES)):
            value = raw.get(name)
            if isinstance(value, str) and value in choices:
                setattr(p, name, value)
        if isinstance(raw.get("keys"), dict):
            for key, value in raw["keys"].items():
                if (key in DEFAULT_KEYS or key in EXTRA_KEYS or key in NUMBER_KEYS) and (
                        isinstance(value, str) and len(value) <= 64):
                    p.keys[key] = value
        return p


@dataclass(frozen=True)
class Target:
    kind: str
    point: tuple
    segment: tuple = ()

    def closest(self, position, scale):
        if not self.segment:
            return self.point
        x, y, ex, ey = self.segment
        dx, dy = ex - x, ey - y
        sx, sy = scale
        length2 = (dx * sx)**2 + (dy * sy)**2
        dot = (position[0] - x) * dx * sx**2 + (position[1] - y) * dy * sy**2
        t = min(1, max(0, dot / length2)) if length2 else 0
        return x + dx*t, y + dy*t

    def distance(self, position, scale):
        # Attack guidance aims at the centre. Arrival uses the entire friendly runway.
        x, y = self.closest(position, scale) if self.kind == "friend" else self.point
        return math.hypot((x-position[0])*scale[0], (y-position[1])*scale[1])


def candidates(objects):
    for obj in objects:
        if obj.icon == "zone_candidate":
            continue
        if obj.type == "airfield" and obj.side in ("friend", "enemy"):
            line = obj.sx, obj.sy, obj.ex, obj.ey
            if any(v is None or not math.isfinite(v) for v in line) or line[:2] == line[2:]:
                continue
            point = ((obj.sx + obj.ex)/2, (obj.sy + obj.ey)/2)
            target = Target(obj.side, point, line)
        elif "bombing_point" in ((obj.type or "").lower(), (obj.icon or "").lower()):
            point = obj.x, obj.y
            target = Target("zone", point)
        else:
            continue
        if all(v is not None and 0 <= v <= 1 for v in point):
            yield target


class Navigation:
    def __init__(self, prefs):
        self.prefs = prefs
        self.reset()

    def reset(self):
        self.slots = {kind: [] for kind in KINDS}
        self.live = {}
        self.selected = self.last_home = None
        self.last_attack = "zone"
        self.waiting = None
        self.cycle = []
        self.paused = False
        self.armed = False
        self.lost_at = None
        self.position = self.heading = None
        self.scale = (1, 1)
        self.calibrated = False

    def observe(self, objects, position, scale, calibrated, heading):
        self.position, self.scale = position, scale
        self.calibrated, self.heading = calibrated, heading
        self.live = {}
        # Keep stable per-map numbers across reordered frames, destruction and respawn.
        for target in sorted(candidates(objects), key=lambda t: t.point):
            slots = self.slots[target.kind]
            for i, point in enumerate(slots, 1):
                if math.dist(target.point, point) < .0005:
                    break
            else:
                slots.append(target.point)
                i = len(slots)
            self.live[target.kind, i] = target

    def distance(self, target):
        return target.distance(self.position, self.scale)

    def ordered(self, kind, order="near"):
        def rank(key):
            target = self.live[key]
            x, y = target.point
            d = self.distance(target)
            if order == "heading" and self.heading is not None:
                bearing = math.degrees(math.atan2((x-self.position[0])*self.scale[0],
                                                  (self.position[1]-y)*self.scale[1]))
                return abs((bearing-self.heading+180) % 360-180), d
            return {"far": -d, "left": x, "right": -x}.get(order, d), key[1]
        return sorted((k for k in self.live if k[0] == kind), key=rank)

    def choose(self, key):
        if key not in self.live:
            return False
        kind = key[0]
        if not self.selected or self.selected[0] != kind:
            self.cycle = self.ordered(kind)
        self.selected = key
        if kind == "friend":
            self.last_home = key
        else:
            self.last_attack = kind
        self.waiting = self.lost_at = None
        # Never bounce between two targets with overlapping arrival radii.
        self.armed = self.calibrated and self.distance(self.live[key]) > self.threshold()
        return True

    def switch(self, action):
        if action in NUMBER_KEYS:
            return self.choose(NUMBER_KEYS[action])
        current = self.selected
        kind = action if action in KINDS else current and current[0]
        ordered = self.ordered(kind)
        if not ordered:
            return False
        if action == "nearest" or current not in ordered:
            self.cycle = ordered
            return self.choose(ordered[0])
        self.cycle = [k for k in self.cycle if k in ordered]
        self.cycle.extend(k for k in ordered if k not in self.cycle)
        step = -1 if action == "previous" else 1
        return self.choose(self.cycle[(self.cycle.index(current)+step) % len(self.cycle)])

    def clear(self):
        self.selected = self.waiting = self.lost_at = None
        self.cycle = []
        self.armed = False

    def custom(self, point):
        self.clear()
        self.selected = ("point", 0)
        self.custom_target = Target("point", point)
        self.armed = self.calibrated and self.distance(self.custom_target) > self.threshold()

    def target(self):
        if self.selected == ("point", 0):
            return self.custom_target
        return self.live.get(self.selected)

    def threshold(self):
        home = self.selected and self.selected[0] == "friend"
        return 1000 * (self.prefs.arrival_km if home else self.prefs.cancel_km)

    def cancel(self, manual=False):
        attack = self.selected and self.selected[0] != "friend"
        self.clear()
        if attack and not self.paused and (self.prefs.manual_return if manual else self.prefs.return_home):
            self.waiting = "manual_home" if manual else "home"
            self.retry()

    def retry(self):
        if self.waiting in ("manual_home", "home"):
            mode = self.prefs.home
            if mode.isdigit():
                return self.choose(("friend", int(mode)))
            if mode == "last" and self.choose(self.last_home):
                return True
            keys = self.ordered("friend", mode)
        else:
            mode = self.prefs.attack
            kinds = {"last": [self.last_attack], "zone_first": ["zone", "enemy"],
                     "enemy_first": ["enemy", "zone"]}.get(mode, [mode])
            if self.waiting == "replace" and self.last_attack not in kinds:
                kinds = [self.last_attack]
            keys = []
            for kind in kinds:
                keys = self.ordered(kind, self.prefs.order)
                if keys:
                    break
        return bool(keys) and self.choose(keys[0])

    def tick(self, now):
        p = self.prefs
        if self.paused or self.position is None:
            self.lost_at = None
            return False
        if self.waiting:
            if ((self.waiting == "home" and not p.return_home)
                    or (self.waiting == "manual_home" and not p.manual_return)
                    or (self.waiting == "out" and not p.outbound)
                    or (self.waiting == "replace" and not p.replace)):
                self.clear()
                return False
            return self.retry()
        if not self.selected:
            return False
        target = self.target()
        if not target:
            if self.selected[0] != "friend" and p.replace:
                if self.lost_at is None:
                    self.lost_at = now
                elif now - self.lost_at >= MISS_SECONDS:
                    self.clear()
                    self.waiting = "replace"
                    self.retry()
                    return True
            else:
                self.lost_at = None
            return False
        self.lost_at = None
        home = target.kind == "friend"
        if not self.calibrated or not (p.outbound if home else p.cancel):
            return False
        if self.distance(target) > self.threshold():
            self.armed = True
        elif self.armed:
            if home:
                self.clear()
                self.waiting = "out"
                self.retry()
            else:
                self.cancel()
            return True
        return False
