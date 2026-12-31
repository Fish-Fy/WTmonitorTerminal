"""地图**静态要素**缓存：占领区 / 出生点 / 我自己的最后位置，按场景存一份。

缓存用途
--------------------------------
`/map_obj.json` 在**出生（部署）界面、阵亡等待界面**会返回 **HTTP 200 + 0 字节**：

    $ curl -s -o - -w '%{http_code} %{size_download}' http://127.0.0.1:8111/map_obj.json
    200 0

而同一时刻 `/map_info.json` 仍是 `valid: true`（底图还在、地图已知）。这种情况下
空响应无法解析为 JSON。轮询器跳过这帧，界面通过缓存显示占领区、出生点和玩家位置。

占领区和出生点在**同一任务内**固定，所以缓存最近任务供空帧时淡显。
同一底图可能复用到不同任务，缓存不能参与当前任务自动缩放，也不能拼接不同任务的点；
玩家位置则记"最后一次已知位置"，淡显并标注，绝不假装是实时的。

存放位置：`data/statics.json`（**一个新的独立文件**，不塞进 `data/maps/<scene>/` ——
那里多出任何文件都会被地图库的合并/清理当成"目录含额外文件"而保留来源、拒绝合并）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path

from . import mapimg
from .mapobj import MapObj, spawn_type

log = logging.getLogger(__name__)

FILE_NAME = "statics.json"
VERSION = 1
MAX_SCENES = 300
_ROUND = 5                      # 归一化坐标保留 5 位: 够用, 又不会因为浮点尾巴天天重写

# 颜色按阵营给（`MapObj.side` 是按颜色反推的, 所以颜色必须是"标准阵营色"才能画对底色）
ZONE_COLORS = {"enemy": "#fa0c00", "friend": "#174dff", "player": "#174dff"}
SPAWN_COLORS = {"enemy": "#fa0c00", "friend": "#174dff"}
SPAWN_DEFAULT = "#cfd8e3"
ZONE_DEFAULT = "#ffffff"
PLAYER_COLOR = "#faC81E"


def statics_path(data_root: Path) -> Path:
    return Path(data_root) / FILE_NAME


def _is_zone(o: MapObj) -> bool:
    return getattr(o, "type", "") == "capture_zone" or getattr(o, "icon", "") == "capture_zone"


def extract(objs) -> list[dict]:
    """从一帧地图对象里只挑**静态要素**（占领区 / 出生点 / 自己），其它一律丢掉。"""
    items: list[dict] = []
    for o in objs or ():
        if getattr(o, "x", None) is None or getattr(o, "y", None) is None:
            continue
        if getattr(o, "is_segment", False):
            continue
        try:
            x, y = round(float(o.x), _ROUND), round(float(o.y), _ROUND)
        except (ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(x) or not math.isfinite(y):
            continue
        if _is_zone(o):
            zone = {"k": "zone", "x": x, "y": y,
                    "label": str(getattr(o, "zone_label", "") or ""),
                    "side": str(getattr(o, "side", "") or ""),
                    "id": getattr(o, "zone_id", -1)}
            if o.zone_contested:
                zone["contested"] = True
            items.append(zone)
        elif kind := spawn_type(o):
            spawn = {"k": "spawn", "x": x, "y": y, "type": kind,
                     "side": str(getattr(o, "side", "") or "")}
            if kind in ("respawn_base_fighter", "respawn_base_bomber"):
                dx, dy = getattr(o, "dx", 0), getattr(o, "dy", 0)
                if dx or dy:
                    spawn.update(dx=dx, dy=dy)
            items.append(spawn)
        elif getattr(o, "is_player", False):
            items.append({"k": "player", "x": x, "y": y,
                          "type": str(getattr(o, "type", "") or "ground_model")})
    return items


def to_objects(items) -> list[MapObj]:
    """缓存记录 → 能直接交给 `MapView.set_map_objects` 的 `MapObj` 列表。"""
    objs: list[MapObj] = []
    for it in items or ():
        if not isinstance(it, dict):
            continue
        x, y = it.get("x"), it.get("y")
        if x is None or y is None:
            continue
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(x) or not math.isfinite(y):
            continue
        kind = str(it.get("k") or "")
        side = str(it.get("side") or "")
        if kind == "zone":
            try:
                zone_id = int(it.get("id", -1))
            except (TypeError, ValueError, OverflowError):
                zone_id = -1
            objs.append(MapObj(type="capture_zone", icon="capture_zone",
                               color=ZONE_COLORS.get(side, ZONE_DEFAULT), x=x, y=y,
                               blink=int(it.get("contested") is True),
                               zone_id=zone_id,
                               zone_label=str(it.get("label") or "")))
        elif kind == "spawn":
            try:
                dx, dy = float(it.get("dx", 0)), float(it.get("dy", 0))
                if not math.isfinite(dx) or not math.isfinite(dy):
                    dx = dy = 0.0
            except (TypeError, ValueError, OverflowError):
                dx = dy = 0.0
            objs.append(MapObj(type=str(it.get("type") or "respawn_base_tank"),
                               dx=dx, dy=dy,
                               color=SPAWN_COLORS.get(side, SPAWN_DEFAULT), x=x, y=y))
        elif kind == "player":
            objs.append(MapObj(type=str(it.get("type") or "ground_model"), icon="player",
                               color=PLAYER_COLOR, x=x, y=y))
    return objs


def fingerprint(items) -> str:
    """静态要素的稳定指纹（用来避免每帧都写盘）。空列表返回空串。"""
    if not items:
        return ""
    raw = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def read_all(data_root: Path) -> dict[str, dict]:
    path = statics_path(data_root)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        log.warning("statics.json 解析失败, 当作空缓存: %s", path)
        return {}
    scenes = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(scenes, dict):
        return {}
    return {name: entry for name, entry in scenes.items()
            if isinstance(entry, dict) and isinstance(entry.get("items"), list)}


def records_for(data_root: Path, scene: str | None) -> list[dict]:
    """某场景缓存的静态要素记录（读盘, 不建目录）。"""
    if not scene:
        return []
    entry = read_all(data_root).get(scene)
    items = entry.get("items") if isinstance(entry, dict) else entry
    return items if isinstance(items, list) else []


def load(data_root: Path, scene: str | None) -> list[MapObj]:
    """某场景缓存的静态要素, 直接可渲染。"""
    return to_objects(records_for(data_root, scene))


def _strip_player(items) -> list[dict]:
    return [it for it in items or () if isinstance(it, dict) and it.get("k") != "player"]


@mapimg.synchronized
def rebind_scenes(data_root: Path, keep: str, sources: list[str]) -> None:
    """改名/合并只保留最近的一份缓存，不拼接同底图不同任务的静态点。"""
    scenes = read_all(data_root)
    entries = [scenes[name] for name in [keep, *sources] if isinstance(scenes.get(name), dict)]
    if not entries or not any(name in scenes for name in sources):
        return
    def saved_at(entry):
        try:
            return int(entry.get("saved", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            return 0
    scenes[keep] = max(entries, key=saved_at)
    for name in sources:
        if name != keep:
            scenes.pop(name, None)
    mapimg.atomic_write(statics_path(data_root), json.dumps(
        {"version": VERSION, "scenes": scenes}, ensure_ascii=False, indent=1).encode("utf-8"))
    # 合并后目标与来源的旧记录都不再可信，必须清掉对应数据根目录的缓存项。
    _forget_scenes(data_root, {keep, *sources})


def _cache_key(data_root: Path, scene: str) -> tuple[str, str]:
    """内存缓存按数据根目录 + 场景区分：不同 data 目录下同名地图互不影响。"""
    return os.path.normcase(os.path.abspath(data_root)), scene


def _forget_scenes(data_root: Path, scenes) -> None:
    """清掉指定场景的写盘节流和最近记录（改名合并、淘汰时用）。"""
    for scene in scenes:
        key = _cache_key(data_root, scene)
        _LAST_WRITE.pop(key, None)
        _LAST_ITEMS.pop(key, None)


_LAST_WRITE: dict[tuple[str, str], float] = {}   # (数据根目录, 场景) -> 上次写盘(monotonic)
_LAST_ITEMS: dict[tuple[str, str], list] = {}    # (数据根目录, 场景) -> 最近一次读到/写入的记录


def remember(data_root: Path, scene: str | None, objs, *,
             player_interval: float = 10.0) -> bool:
    """见 _remember_locked。先在内存里判断：没变化、或只是玩家挪了位置且还在节流窗口内，
    就直接返回 —— 不读 statics.json，也不拿地图库的锁（界面线程每帧都会调用这里，
    以前每帧整文件读一遍，地图库合并期间界面还会被锁卡住）。"""
    if not scene:
        return False
    items = extract(objs)
    if not items:
        return False
    key = _cache_key(data_root, scene)
    known = _LAST_ITEMS.get(key)
    if known is not None:
        if known == items:
            return False
        if (_strip_player(known) == _strip_player(items)
                and time.monotonic() - _LAST_WRITE.get(key, 0.0) < player_interval):
            return False
    return _remember_locked(data_root, scene, items, player_interval)


@mapimg.synchronized
def _remember_locked(data_root: Path, scene: str, items: list[dict], player_interval: float) -> bool:
    """把这一帧里的静态要素记下来（有变化才写盘）。

    * **没有任何静态要素时绝不写** —— 免得多帧空数据把缓存擦掉;
    * 占领区/出生点变了 ⇒ 立刻写;
    * **只有我自己的位置变了** ⇒ 最多每 `player_interval` 秒写一次。
      玩家每秒都在动, 不节流就是 2 次/秒的 fsync + 原子替换, 纯属糟蹋盘。
    """
    scenes = read_all(data_root)
    key = _cache_key(data_root, scene)
    old = (scenes.get(scene) or {}).get("items")
    if old == items:
        _LAST_ITEMS[key] = items
        return False
    if old and _strip_player(old) == _strip_player(items):
        now = time.monotonic()
        if now - _LAST_WRITE.get(key, 0.0) < player_interval:
            _LAST_ITEMS[key] = old
            return False                      # 只是玩家挪了个位置: 等下一次节流窗口再写
    scenes[scene] = {"saved": int(time.time()), "items": items}
    evicted: set[str] = set()
    if len(scenes) > MAX_SCENES:                       # 太大就按保存时间丢最老的
        ordered = sorted(scenes.items(),
                         key=lambda kv: int((kv[1] or {}).get("saved", 0) or 0))
        kept = dict(ordered[-MAX_SCENES:])
        evicted = set(scenes) - set(kept)
        scenes = kept
    payload = {"version": VERSION, "scenes": scenes}
    mapimg.atomic_write(statics_path(data_root),
                        json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"))
    if evicted:
        # 被淘汰的场景不能再留在内存里，否则同一份数据会被误判为"已保存过"而不再写盘。
        _forget_scenes(data_root, evicted)
    if scene in scenes:
        _LAST_WRITE[key] = time.monotonic()
        _LAST_ITEMS[key] = items
    return True
