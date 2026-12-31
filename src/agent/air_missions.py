"""空战简报。只在读取时补全，原布局索引、方案 ID、实时战区互相独立。"""
from __future__ import annotations

from .fitting import activity_bbox, fit_square
from .mapobj import MapObj, parse_map_objects
from .zone_respawn import ZONE_KINDS

MODE_LABELS = {"arcade": "街机", "realistic": "历史", "hardcore": "全真", "other": "特殊任务"}
VARIANT_LABELS = {"low": "低档", "mid": "中档", "high": "高档"}
BR_BANDS = ((0, 3), (4, 7), (8, 12), (13, 17), (18, 28), (29, 50))
# 只记录官方明确列出的任务范围，不从机场档位或地图尺寸推断匹配范围。
# https://warthunder.com/en/news/8337/current/ （2023 年公告，非实时轮换）
BR_LIMITS = {
    "air_afghan_bfdn": (0, 3), "air_vietnam_bfdn": (0, 3),
    "air_vietnam_generic_bfd_norespawn": (0, 3),
    "rice_terraces_bfd_norespawn": (4, 12), "spain_bfd_norespawn": (4, 12),
    "kursk_prohorovka_bfd_norespawn": (4, 17),
    "air_pyrenees_bfd_norespawn": (9, 50), "equatorial_island_bfd_norespawn": (9, 50),
    "malta_bfd_norespawn": (9, 50), "peleliu_bfd_norespawn": (9, 50),
    "midway_bfd_norespawn": (9, 50), "malta_alt_chapter2_bfd_norespawn": (14, 50),
}


def br_text(bounds):
    a, b = bounds
    lo = f"{1+a/3:.1f}"
    if b == 50:
        return lo + "+"
    return lo if a == b else f"{lo}–{1+b/3:.1f}"


def overlaps(a, b):
    return max(a[0], b[0]) <= min(a[1], b[1])


def preview_ranges(bands, bomb_ranges, variants, limits):
    """交叉切分机场和轰炸区的档位，两个阈值可以相差一个 BR 步长。"""
    lo, hi = limits or (0, 50)
    cuts = {lo, hi+1}
    for a, b, *_ in bands:
        cuts.update((a, b+1))
    if len(variants) > 1:
        for a, b in bomb_ranges.values():
            cuts.update((a, b+1))
    cuts = sorted(x for x in cuts if lo <= x <= hi+1)
    result = []
    for a, end in zip(cuts, cuts[1:]):
        sites = next((s for left, right, s in bands if left <= a <= right), ())
        index = next((i for i, (tag, _) in enumerate(variants)
                      if overlaps((a, a), bomb_ranges.get(tag, (0, 50)))), 0)
        if result and result[-1][1:] == (index, sites):
            a = result.pop()[0][0]
        result.append(((a, end-1), index, sites))
    return tuple(result)


def mission_mode(source: str) -> str | None:
    path = str(source or "").replace("\\", "/").lower()
    if "/helicopters/" in path or "/ffa_race/" in path or "/training/testflight/" in path:
        return "other"
    if "/planes/" not in path:
        return None
    branch = path.split("/planes/", 1)[1].split("/", 1)[0]
    return {"historical": "realistic", "arcade": "arcade", "simulator": "hardcore",
            "enduring_confrontation": "hardcore"}.get(branch, "other")


def briefings(meta: dict) -> list[dict]:
    """按关卡和文件路径取补充数据。无简报图标但有战区的任务追加在末尾。"""
    layouts = meta.get("public_layouts") or []
    level = meta.get("public_level")
    if str(meta.get("public_image") or "").lower().endswith("_tankmap.png"):
        return layouts
    if not level and not any(mission_mode(t.get("source")) for t in layouts if isinstance(t, dict)):
        return layouts
    from ._air_briefings import COORDS, MISSIONS
    from ._flight_sites import FLIGHTS, SPECIAL
    from ._local_air_tasks import TASKS

    rows = list(layouts)
    sources = {t.get("source") for t in rows if isinstance(t, dict)}
    ids = {t.get("id") for t in rows if isinstance(t, dict)}
    if level:
        for source, (location, key, name) in MISSIONS.items():
            if location == level and key not in ids and source not in sources:
                rows.append({"id": key, "source": source, "name": name, "objects": []})
        for source, (location, key, name, spawn, route) in SPECIAL.items():
            if location == level and key not in ids and source not in sources:
                rows.append({"id": key, "source": source, "name": name, "objects": [],
                             "flight_spawn": spawn, "race_route": route})
        for source, (location, name, _, _) in TASKS.items():
            key = source.rsplit("/", 1)[-1].removesuffix(".blk") + "/"
            if location == level and not any(t.get("id") == key or t.get("source") == source
                                              for t in rows if isinstance(t, dict)):
                rows.append({"id": key, "source": source, "name": name, "objects": []})
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        source = row.get("source")
        mode = mission_mode(source)
        if not mode:
            continue
        variants = COORDS.get(source, ()) if source in MISSIONS and level == MISSIONS[source][0] else ()
        location, bands, ranges = FLIGHTS.get(source, (None, (), {}))
        if source in TASKS and level == TASKS[source][0]:
            location, _, variants, bands = TASKS[source]
            ranges = {}
        if not level or location != level:
            bands, ranges = (), {}
        title, *tags = (row.get("name") or row.get("id") or source).split(" · ")
        tags = [tag for tag in tags if tag not in ("通用", *MODE_LABELS.values())]
        if "/historical/bfd_ec/" in source:
            tags.insert(0, "EC")
        if variants and "含候选轰炸区" not in tags:
            tags.append("含候选轰炸区")
        name = " · ".join([title, MODE_LABELS[mode], *tags])
        if row.get("flight_spawn"):
            bands = ((0, 50, (row["flight_spawn"],)),)
        limits = BR_LIMITS.get(source.rsplit("/", 1)[-1].removesuffix(".blk")) if mode == "realistic" else None
        rows[i] = dict(row, name=name, bomb_variants=variants, br_limits=limits,
                       flight_ranges=preview_ranges(bands, ranges, variants, limits))
    return rows


def preview_objects(layout, variant=0):
    objects = parse_map_objects(layout.get("objects", []))
    ranges = layout.get("flight_ranges")
    if ranges:
        _, variant, sites = ranges[variant if 0 <= variant < len(ranges) else 0]
        # 简报中的坦克箭头表示地面战线，不是空战玩家的出生点。
        if "/planes/" in layout.get("source", ""):
            objects = [o for o in objects if o.type != "respawn_base_tank"]
        if any(s[0] in ("fighter", "carrier") for s in sites):
            objects = [o for o in objects if o.type not in ("respawn_base_fighter", "respawn_base_bomber")]
        for role, team, x, y, a, b in sites:
            color = "#174dff" if team == 1 else "#fa0c00"
            if role in ("field", "reload"):
                objects.append(MapObj(type="airfield", icon=role, color=color, sx=x, sy=y, ex=a, ey=b))
            else:
                kind = "bomber" if role in ("bomber", "heavy") else "fighter"
                objects.append(MapObj(type="respawn_base_"+kind, icon=role, color=color, x=x, y=y, dx=a, dy=b))
        route = layout.get("race_route")
        if route:
            objects.extend(MapObj(type="race_route", sx=x, sy=y, ex=a, ey=b)
                           for (x,y), (a,b) in zip(route, route[1:]+route[:1]))
    variants = layout.get("bomb_variants")
    if not variants:
        return objects
    # 一些旧简报把最后读到的高档点写成了固定目标，不能和选中档位叠画。
    objects = [o for o in objects if o.type not in ZONE_KINDS and o.icon not in ZONE_KINDS]
    _, teams = variants[variant if 0 <= variant < len(variants) else 0]
    for kind, points in zip(("defending_point", "bombing_point"), teams):
        objects.extend(MapObj(type=kind, icon="zone_candidate", x=x, y=y) for x, y in points)
    return objects


def arcade_view(layout, objects):
    """按可见任务点估算离线取景，不把取景框当成真实战斗边界。"""
    if mission_mode(layout.get("source")) != "arcade":
        return None
    points = {(o.x, o.y) for o in objects if o.x is not None and o.y is not None
              and 0 <= o.x <= 1 and 0 <= o.y <= 1}
    for obj in objects:
        if obj.is_segment and obj.type == "airfield":
            points.update(((obj.sx, obj.sy), (obj.ex, obj.ey)))
    if len(points) < 2:
        return None
    x, y, side = fit_square(activity_bbox(points), .78)
    side = min(1., max(.15, side))
    return (max(side/2, min(1-side/2, x)), max(side/2, min(1-side/2, y)), side)
