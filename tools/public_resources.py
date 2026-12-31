"""公开版资源只取自已核对的发布包和固定摘要的匿名交战数据。"""
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
from zipfile import ZipFile

from src.agent.bundled_maps import COLOGNE_FILES, COLOGNE_SCENES, COLOGNE_UPDATE, TASK_CROPS_UPDATE
from src.agent.heatmaps import BUNDLED_HEATMAP_PACK
from src.agent.mapimg import safe_scene_name
from src.agent.replay_analysis import mission_key
from src.agent.spawn_detection import ASSET


BASELINE = "WTMonitorTerminal-v1.2.3-Windows-x64.zip"
BASELINE_SHA = "7aa30f394bf88fcab7ef1210be56fff924670d6f93f60096a53ceb9d865e5a81"
REPLAYS = Path("assets/replays.zip")
REPLAYS_SHA = "f97b2f58ec576f43d84a59654e8e73fd1fe9c3036c7fe4fa513f0e1e7b9d6fe0"
HEATMAP_SHA = "1ebc3d9f1c1b53b6237b18410638201cfd2ecac023b0e9e64f8dfead34d4b659"


def verify_file(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"文件与已审核的公开数据不一致，停止构建：{path.name}")


def read_baseline(baseline, stage, maps):
    """只读取已发布的地图与指定资源，不收集日常地图库。"""
    verify_file(baseline, BASELINE_SHA)
    scenes = set()
    with ZipFile(baseline) as archive:
        def copy_member(member, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, destination.open("xb") as out:
                shutil.copyfileobj(src, out)

        for rel in (ASSET, TASK_CROPS_UPDATE, BUNDLED_HEATMAP_PACK):
            copy_member("WTMonitorTerminal/_internal/" + rel.as_posix(), stage / rel)
        for name in archive.namelist():
            if not name.startswith("WTMonitorTerminal/data/maps/"):
                continue
            parts = PurePosixPath(name).parts
            if len(parts) != 5 or parts[4] not in COLOGNE_FILES:
                raise ValueError("地图基准包包含非预期文件")
            scene = parts[3]
            if scene in (".", "..") or safe_scene_name(scene) != scene:
                raise ValueError("地图基准包目录不合法")
            scenes.add(scene)
            copy_member(name, maps / scene / parts[4])
    if len(scenes) != 231 or not set(COLOGNE_SCENES) <= scenes:
        raise ValueError("公开地图或圣诞科隆缺失")
    for scene in COLOGNE_SCENES:
        shutil.copytree(maps / scene, stage / COLOGNE_UPDATE / scene)


def validate_replays(path, maps):
    verify_file(path, REPLAYS_SHA)
    layouts = set()
    for folder in maps.iterdir():
        if not all((folder / name).is_file() for name in COLOGNE_FILES):
            raise ValueError(f"公开地图不完整：{folder.name}")
        meta = json.loads((folder / "meta.json").read_bytes())
        image = meta.get("public_image", "")
        if image.endswith(("_tankmap.png", "_tankmap$hq")) or (
                image == "/map.img" and "ground" in meta.get("kinds", [])):
            layouts.update(mission_key(meta.get("public_level"), row)
                           for row in meta.get("public_layouts", []))
    with ZipFile(path) as archive:
        tasks = set(archive.namelist()) - {"vehicles"}
        if not tasks <= layouts:
            raise ValueError(f"公开地图库缺少 {len(tasks - layouts)} 个回放任务")
        vehicles = json.loads(archive.read("vehicles"))
        games = events = 0
        for key in tasks:
            _, _, rows = json.loads(archive.read(key))
            if any(len(row) != 11 or row[7] not in vehicles or row[8] not in vehicles for row in rows):
                raise ValueError(f"交战记录格式异常：{key}")
            games += len({row[0] for row in rows})
            events += len(rows)
    totals = (len({k.split("/")[0] for k in tasks}), len(tasks), games, events, len(vehicles))
    if totals != (56, 277, 4006, 244838, 1231):
        raise ValueError(f"回放数据与发布说明不符：{totals}")
    return dict(zip(("maps", "tasks", "games", "events", "vehicles"), totals))


def stage_resources(root, stage, maps, heatmaps=None):
    read_baseline(root / "release" / BASELINE, stage, maps)
    if heatmaps is not None:
        verify_file(heatmaps, HEATMAP_SHA)
    verify_file(stage / BUNDLED_HEATMAP_PACK, HEATMAP_SHA)
    # 不信任同名的用户自定义包。对复制后的字节再次核对，防止读到已更换的文件。
    source = root / REPLAYS
    verify_file(source, REPLAYS_SHA)
    shutil.copyfile(source, stage / REPLAYS)
    return validate_replays(stage / REPLAYS, maps)


def verify_resources(stage, resources, package_data):
    """源码自检也要核对实际构建目录，防止数据清单漏项。"""
    for source, directory in package_data:
        src = stage / source
        files = sorted(src.rglob("*")) if src.is_dir() else [src]
        for file in files:
            if not file.is_file():
                continue
            dest = resources / directory / (file.relative_to(src) if src.is_dir() else file.name)
            if not dest.is_file() or file.read_bytes() != dest.read_bytes():
                raise ValueError(f"程序资源缺失或不一致：{dest.relative_to(resources)}")
