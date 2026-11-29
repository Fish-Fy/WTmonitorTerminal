"""Apply public map data shipped with the program update."""

import hashlib
import json
import logging
from pathlib import Path

from . import mapimg

SCENE = "日耀之城"
SUN_CITY_UPDATE = Path("map-updates/sun-city-2.61")
TASK_CROPS_UPDATE = Path("map-updates/task-crops.json")
SUN_CITY_SHA256 = "726502ce7b53a7abef970f1055b98fce2d764ae2ef6a8dab5454ffd88f61ccf5"
OLD_SUN_CITY_SHA256 = {
    "a658bba768fcc52fb1692a9778f83861b1a4c876f50bf3c26da27a2f758b1658",
    "9c730a8715deaa513bfa188078dc3354eacf470b84252e1bbbbdeae791aa377e",
}
log = logging.getLogger(__name__)


def public_layout_key(layout: dict) -> str:
    objects = [{key: obj[key] for key in ("x", "y", "type", "color", "icon", "zone_label")
                if key in obj} for obj in layout["objects"]]
    encoded = json.dumps([layout.get("id"), layout.get("source"), objects],
                         sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


@mapimg.synchronized
def install_task_crops(data_root: Path, resources: Path) -> None:
    supplied = resources / TASK_CROPS_UPDATE
    if not supplied.is_file():
        return
    try:
        maps = json.loads(supplied.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.exception("Could not read the public task crops")
        return
    for scene, entry in maps.items():
        try:
            meta = mapimg.read_meta(data_root, scene)
            pending = [(layout, entry["layouts"].get(public_layout_key(layout)))
                       for layout in meta.get("public_layouts", [])
                       if isinstance(layout, dict) and "crop_bounds" not in layout
                       and isinstance(layout.get("objects"), list)]
            pending = [(layout, bounds) for layout, bounds in pending if bounds is not None]
            if not pending:
                continue
            with mapimg.map_cache_path(data_root, scene).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != entry["base_sha256"]:
                    continue
            for layout, bounds in pending:
                layout["crop_bounds"] = bounds
            mapimg.write_meta(data_root, scene, meta)
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("Could not install public task crops for %s", scene)


@mapimg.synchronized
def install_sun_city(data_root: Path, resources: Path) -> None:
    supplied = resources / SUN_CITY_UPDATE
    applied = data_root / ".map-updates" / SUN_CITY_UPDATE.name
    if not supplied.is_dir() or applied.is_file():
        return
    try:
        base = mapimg.map_cache_path(data_root, SCENE)
        current = hashlib.sha256(base.read_bytes()).hexdigest() if base.is_file() else None
        if current is not None and current not in OLD_SUN_CITY_SHA256 and current != SUN_CITY_SHA256:
            mapimg.atomic_write(applied, b"custom\n")
            return
        image = (supplied / "base.png").read_bytes()
        if hashlib.sha256(image).hexdigest() != SUN_CITY_SHA256:
            raise ValueError("Unexpected Sun City map checksum")
        public = json.loads((supplied / "meta.json").read_text(encoding="utf-8"))
        thumbnail = (supplied / "thumb.png").read_bytes()
        meta = mapimg.read_meta(data_root, SCENE)
        for key in ("kinds", "kind_rule", "public_level", "public_layouts"):
            if key in public:
                meta.setdefault(key, public[key])
        for key in ("public_image", "public_source"):
            meta[key] = public[key]
        if current != SUN_CITY_SHA256:
            mapimg.atomic_write(base, image)
        preview = base.with_name("thumb.png")
        if not preview.is_file() or preview.stat().st_mtime_ns < base.stat().st_mtime_ns:
            mapimg.atomic_write(preview, thumbnail)
        mapimg.atomic_write(mapimg.meta_path(data_root, SCENE),
                            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        mapimg.atomic_write(applied, b"installed\n")
    except (OSError, ValueError, KeyError):
        log.exception("Could not install the Sun City map update")
