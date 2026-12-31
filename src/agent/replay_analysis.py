"""Offline analysis of all or one mission on the selected map."""
from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
from zipfile import ZipFile


def replay_path(data_root: Path, resources: Path) -> Path:
    """保留用户自己的数据，缺失时使用随程序更新的只读副本。"""
    custom = data_root / "replays.zip"
    return custom if custom.is_file() else resources / "assets" / "replays.zip"


def mission_key(level, layout):
    return f"{level}/{Path(layout.get('source') or '').stem}"


SIDE_ORDER = ('北侧', '南侧', '西侧', '东侧')
OPPOSITE = {1: 2, 2: 1, 3: 4, 4: 3}


def read_map(path, level):
    with ZipFile(path) as archive:
        vehicles = json.loads(archive.read('vehicles'))
        prefix = f'{level}/'
        names, seen = [], set()
        for name in archive.namelist():
            if (not name.startswith(prefix) or name == prefix or name in seen):
                continue
            seen.add(name)
            names.append(name)
        if not names:
            raise KeyError(level)
        tasks, present = [], []
        for name in names:
            _, task_sides, events = json.loads(archive.read(name))
            tasks.append((name, task_sides, events))
            for side in task_sides:
                if side and side not in present:
                    present.append(side)
    sides = [side for side in SIDE_ORDER if side in present]
    sides.extend(side for side in present if side not in sides)
    numbers = {side: index + 1 for index, side in enumerate(sides)}
    games, events = {}, []
    for task_key, task_sides, rows in tasks:
        remap = {0: 0, 1: numbers.get(task_sides[0], 0) if len(task_sides) > 0 else 0,
                 2: numbers.get(task_sides[1], 0) if len(task_sides) > 1 else 0}
        for row in rows:
            row[0] = games.setdefault((task_key, row[0]), len(games))
            row[2] = remap.get(row[2], 0)
            events.append(row)
    return events, vehicles, sides, len(tasks)


def read_task(path, level, layout):
    with ZipFile(path) as archive:
        vehicles = json.loads(archive.read('vehicles'))
        crop, sides, events = json.loads(archive.read(mission_key(level, layout)))
    target = layout.get('crop_bounds') or [0, 0, 1, 1]
    if crop != target:
        for i in (0, 1):
            scale = (target[i+2]-target[i])/(crop[i+2]-crop[i])
            for row in events:
                for j in (i+3, i+5):
                    row[j] = target[i]+(row[j]-crop[i])*scale
    return events, vehicles, sides


@dataclass
class Selection:
    kills: int = 0
    deaths: int = 0
    games: set = field(default_factory=set)
    ranking: Counter = field(default_factory=Counter)
    points: list = field(default_factory=list)
    pairs: list = field(default_factory=list)


def select(events, cars, filters, box=None):
    result = Selection()
    side, types = filters['side'], filters['types']
    vehicle = filters['vehicle']
    query = filters['query'].strip().casefold()
    lo, hi = filters['lo']*1000, filters['hi']*1000
    by_kill = filters['mode'] == 'kill'

    def matches(team, key, br, x, y):
        if side and side != team or vehicle and key != vehicle:
            return False
        if box and not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
            return False
        name, category, english = cars[key]
        return (filters['minimum'] <= br <= filters['maximum']
                and (not types or category in types)
                and (not query or vehicle or query in f'{name} {key} {english}'.casefold()))

    for game, ms, team, x, y, u, v, k, d, kb, db in events:
        if not lo <= ms < hi and not (ms == hi and filters.get('through_end')):
            continue
        kill = matches(team, k, kb, x, y)
        opposite = OPPOSITE.get(team, 0)
        death = matches(opposite, d, db, u, v)
        result.kills += kill
        result.deaths += death
        if box is not None:
            if kill if by_kill else death:
                result.games.add(game)
                result.pairs.append((x, y, u, v))
                result.ranking[d if by_kill else k] += 1
        else:
            if kill or death:
                result.games.add(game)
            if kill and filters['kills']:
                result.points.append((0, x, y))
            if death and filters['deaths']:
                result.points.append((1, u, v))
    return result
