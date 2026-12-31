"""从白名单源文件构建无个人信息的 Windows 便携版，不改动个人配置或旧 dist。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import hashlib
from importlib.metadata import distribution
import json
import marshal
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from threading import Event
import types
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml
from src.config import Config, load_config
from src import updater
from tools import public_resources
from src.agent.heatmaps import BUNDLED_HEATMAP_PACK, HeatmapArchive


SELF_SIGN_SCRIPT = "自签名.ps1"
UPDATE_INSTRUCTIONS = """WTMonitorTerminal 战术终端 · 程序更新包

请在已安装的战术终端中点击「检查更新」，下载并校验后选择「安装新版」。完整程序更新包和轻量更新包均供这个功能使用。
看到 light-update.json 表示这是轻量更新包。更新器会校验并复用旧版运行库来补齐新程序；直接解压到空目录会缺少运行文件。
首次安装、手动重装或旧终端启动失败时，请下载不含 Update 的完整便携包。

能打开终端时，从「检查更新」下方点击「诊断」，再选择「复制诊断报告」。
无法打开时，请把已安装目录下的 logs 文件夹打包发送。日志中用户目录显示为 ~，局域网地址会被隐去，不主动记录昵称和聊天内容；发送前可以先打开看一下。
"""


def strip_local_sections(source: str, section: str) -> str:
    if f"# BEGIN LOCAL {section}" not in source and f"# END LOCAL {section}" not in source:
        return source
    kept = []
    inside = False
    complete = 0
    for line in source.splitlines(keepends=True):
        marker = line.strip()
        if marker == f"# BEGIN LOCAL {section}":
            if inside:
                raise ValueError("Nested local section")
            inside = True
        elif marker == f"# END LOCAL {section}":
            if not inside:
                raise ValueError("Unmatched local section end marker")
            inside = False
            complete += 1
        elif not inside:
            kept.append(line)
    if inside or not complete:
        raise ValueError("Unclosed or missing local section")
    return "".join(kept)


def public_config():
    config = json.loads(json.dumps(asdict(Config())))
    config.pop("load_issues", None)  # 运行时诊断字段，不写进配置文件
    config["identity"]["my_nick"] = ""
    config["config_blk_path"] = ""
    config["alerts"]["sound_file"] = ""
    config["data_dir"] = "data"
    config["web"]["enabled"] = False
    config["web"]["host"] = "0.0.0.0"
    return config


def sensitive_tokens():
    nick = load_config(ROOT / ("config.yaml" if (ROOT / "config.yaml").is_file() else "config.example.yaml")).identity.my_nick
    values = [nick, str(Path.home()), str(ROOT), Path.home().name]
    if os.environ.get("USERNAME"):
        values.append(os.environ["USERNAME"])
    return sorted({value for value in values if value and len(value) >= 4}, key=len, reverse=True)


def check_text(text, tokens, location, findings):
    folded = text.replace("/", "\\").casefold()
    if any(token.replace("/", "\\").casefold() in folded for token in tokens):
        findings.append(location)


def audit_code(code, tokens, location, findings, filenames):
    if isinstance(code, types.CodeType):
        filenames.add(code.co_filename)
        check_text(code.co_filename, tokens, location + ":filename", findings)
        for index, value in enumerate(code.co_consts):
            audit_code(value, tokens, f"{location}:{index}", findings, filenames)
    elif isinstance(code, str):
        check_text(code, tokens, location, findings)
    elif isinstance(code, (tuple, list, frozenset)):
        for value in code:
            audit_code(value, tokens, location, findings, filenames)


def audit(payload, work, tokens, map_files=()):
    from PyInstaller.archive.readers import CArchiveReader
    from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader
    findings = []
    filenames = set()
    blocked_names = {"hud_capture", "roster", "schemes", "data", ".venv", ".git", ".mnemon", "tests", "AGENT.md", "selfsigned.cer"}
    blocked_extensions = {".pfx", ".p12", ".key", ".cer", ".log", ".lnk", ".pdb", ".sqlite", ".sqlite3", ".jsonl", ".wtreplay"}
    file_count = 0
    for file in payload.rglob("*"):
        if not file.is_file():
            continue
        relative = file.relative_to(payload)
        if (any(part in blocked_names for part in relative.parts) and relative not in map_files
                or file.suffix.lower() in blocked_extensions):
            findings.append(str(relative) + ":forbidden-file")
        check_text(str(relative), tokens, str(relative) + ":path", findings)
        data = file.read_bytes()
        for token in tokens:
            if any(encoded in data for encoded in (token.encode("utf-8"), token.encode("utf-16-le"))):
                findings.append(str(relative) + ":private-bytes")
                break
        file_count += 1
    executable = payload / "WTMonitorTerminal.exe"
    archive = CArchiveReader(str(executable))
    modules = 0
    for name, entry in archive.toc.items():
        if entry[-1] in ("s", "m", "M"):
            audit_code(marshal.loads(archive.extract(name)), tokens, name, findings, filenames)
        elif name.endswith(".pyz"):
            pyz_path = work / "audit.pyz"
            pyz_path.write_bytes(archive.extract(name))
            pyz = ZlibArchiveReader(str(pyz_path))
            for module in pyz.toc:
                if module in ("src.agent.hud_capture", "src.ui.sortie_briefing"):
                    findings.append(module + ":private-module")
                value = pyz.extract(module)
                audit_code(value, tokens, module, findings, filenames)
                modules += 1
    for library in payload.rglob("base_library.zip"):
        with zipfile.ZipFile(library) as archive:
            for member in archive.namelist():
                if member.endswith(".pyc"):
                    audit_code(marshal.loads(archive.read(member)[16:]), tokens, member, findings, filenames)
    if findings:
        (work / "privacy-findings.json").write_text(json.dumps(findings, ensure_ascii=False, indent=2), encoding="utf-8")
        raise RuntimeError(f"隐私检查未通过，发现 {len(findings)} 项；详情仅保存在本机构建目录")
    configs = list(payload.rglob("config.yaml"))
    assert configs
    for path in configs:
        cfg = load_config(path)
        assert not cfg.identity.my_nick and not cfg.config_blk_path and not cfg.alerts.sound_file
        assert cfg.data_dir == "data" and not cfg.web.enabled
    return {"files": file_count, "python_modules": modules, "code_filenames": len(filenames),
            "private_findings": 0, "personal_data_included": False}


def program_files(root):
    return {file.relative_to(root).as_posix(): file for file in sorted(root.rglob("*"))
            if file.is_file() and file.relative_to(root).parts[0] in updater.UNITS}


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_archive(temporary_zip, output):
    sha = file_sha256(temporary_zip)
    with temporary_zip.open("rb") as packed, output.open("xb") as dest:
        shutil.copyfileobj(packed, dest)
    output.with_suffix(".sha256").write_text(f"{sha}  {output.name}\n", encoding="ascii")
    return {"archive": output.name, "bytes": output.stat().st_size, "sha256": sha}


def archive_payload(payload, temporary_zip, *, program_only=False):
    with zipfile.ZipFile(temporary_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for file in sorted(payload.rglob("*")):
            relative = file.relative_to(payload)
            if file.is_file() and (not program_only or relative.parts[0] in updater.UNITS):
                name = Path("WTMonitorTerminal") / relative
                if program_only and relative.as_posix() == "使用说明.txt":
                    archive.writestr(name.as_posix(), UPDATE_INSTRUCTIONS.encode("utf-8-sig"))
                else:
                    archive.write(file, name)
    if program_only:
        updater.extract_update(temporary_zip, temporary_zip.parent / "validate-update",
                               updater.read_version(payload / "_internal"), Event())
    else:
        with zipfile.ZipFile(temporary_zip) as archive:
            if archive.testzip() is not None:
                raise RuntimeError("公开版 ZIP 校验失败")


def verify_light_base(base_package):
    if base_package.with_suffix(".sha256").read_text(encoding="ascii").split() != [
            file_sha256(base_package), base_package.name]:
        raise ValueError(f"运行库基准包的 SHA-256 校验失败：{base_package.name}")


def build_light_archive(payload, base_package, base_tag, target_tag, temporary_zip, app_resources):
    verify_light_base(base_package)
    work = temporary_zip.parent
    baseline = work / "light-baseline"
    updater.extract_update(base_package, baseline, base_tag, Event())
    previous = program_files(baseline)
    files = program_files(payload)
    instructions = work / "update-instructions.txt"
    instructions.write_text(UPDATE_INSTRUCTIONS, encoding="utf-8-sig", newline="")
    files["使用说明.txt"] = instructions
    reuse = {}
    target = {name: (path.stat().st_size, file_sha256(path)) for name, path in files.items()}
    with zipfile.ZipFile(temporary_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, source in files.items():
            earlier = previous.get(name)
            size, digest = target[name]
            if (name.split("/", 1)[0] in {"_internal", "licenses"} and name not in app_resources and earlier is not None
                    and earlier.stat().st_size == size and file_sha256(earlier) == digest):
                reuse[name] = (size, digest)
            else:
                archive.write(source, f"WTMonitorTerminal/{name}")
        if not reuse:
            raise ValueError("目标版本没有可以复用的程序文件")
        archive.writestr(updater.LIGHT_MANIFEST, json.dumps({"format": 1, "reuse": reuse}, ensure_ascii=False))
    rebuilt = work / "validate-light"
    updater.extract_update(temporary_zip, rebuilt, target_tag, Event(), installed=baseline)
    if {name: (path.stat().st_size, file_sha256(path)) for name, path in program_files(rebuilt).items()} != target:
        raise RuntimeError("轻量更新重建后的程序文件与完整更新不一致")
    return {"baseline": base_tag, "reused_files": len(reuse), "bundled_files": len(files) - len(reuse)}


def prepare_public_source(stage, maps, release_version, heatmaps=None):
    nick = load_config(ROOT / ("config.yaml" if (ROOT / "config.yaml").is_file() else "config.example.yaml")).identity.my_nick
    tokens = sensitive_tokens()
    findings = []
    # 白名单：只复制程序源码和手机网页，绝不复制项目目录、个人 assets 目录或 data。
    source_files = [ROOT / "main.py", *sorted((ROOT / "src").rglob("*.py")),
                    *(ROOT / "src/web/static" / name for name in ("app.js", "index.html", "style.css"))]
    for source in source_files:
        if not source.is_file() or "__pycache__" in source.parts:
            continue
        relative = source.relative_to(ROOT)
        if relative.as_posix() in ("src/ui/sortie_briefing.py", "src/agent/hud_capture.py"):
            continue
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        text = source.read_text(encoding="utf-8")
        if relative == Path("src/ui/main_window.py"):
            text = strip_local_sections(text, "AUDIO")
        if relative == Path("src/agent/poller.py"):
            text = strip_local_sections(text, "HUD")
        if any(word in text for word in ("hud_capture", "sortie_briefing", "_tigris_chime", "BEGIN LOCAL")):
            raise ValueError(f"公开版仍有本地功能引用：{relative}")
        if relative.suffix == ".py":
            compile(text, str(relative), "exec")
        if nick:
            text = re.sub(re.escape(nick), "示例玩家", text, flags=re.IGNORECASE)
        check_text(text, tokens, str(relative), findings)
        destination.write_text(text, encoding="utf-8")
    if findings:
        raise ValueError(f"源码含本机信息：{findings}")
    shutil.copyfile(ROOT / "tools/public_launcher.py", stage / "launcher.py")
    shutil.copyfile(ROOT / "tools/public_smoke.py", stage / "share_smoke.py")
    config = "# 公开分享版默认配置；填写自己的游戏昵称后启用阵营识别。\n" + yaml.safe_dump(
        public_config(), allow_unicode=True, sort_keys=False)
    (stage / "config.yaml").write_text(config, encoding="utf-8")
    package_data = [("config.yaml", "."), ("src/web/static", "src/web/static")]
    for asset in ("assets/app.ico", "assets/fonts/rajdhani/Rajdhani-Bold.ttf",
                  "assets/fonts/rajdhani/OFL.txt"):
        destination = stage / asset
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / asset, destination)
        package_data.append((asset, Path(asset).parent.as_posix()))
    replay_counts = public_resources.stage_resources(ROOT, stage, maps, heatmaps)
    package_data.extend([("assets/spawn-detection.json", "assets"), ("assets/replays.zip", "assets"),
                         ("map-updates", "map-updates")])
    destination = stage / BUNDLED_HEATMAP_PACK
    with zipfile.ZipFile(destination) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        levels = manifest["images"]
        if not levels or set(archive.namelist()) != {"manifest.json", *(entry["file"] for entry in levels.values())}:
            raise ValueError("Unexpected contents in heatmap archive")
    heatmaps = HeatmapArchive(stage, stage)
    for level in levels:
        if (asset := heatmaps.find(level)) is None or asset.bounds is None:
            raise ValueError(f"Invalid bundled heatmap or missing map bounds: {level}")
        asset.read()
    heatmap_count = len(levels)
    package_data.append((BUNDLED_HEATMAP_PACK.as_posix(), BUNDLED_HEATMAP_PACK.parent.as_posix()))
    attribution = "licenses/WT-Heatmaps.txt"
    (stage / attribution).parent.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "assets/WT-Heatmaps.txt", stage / attribution)
    package_data.append((attribution, "licenses"))
    if release_version:
        (stage / updater.VERSION_FILE).write_text("v" + release_version + "\n", encoding="ascii")
        package_data.append(("update-version.txt", "."))   # 安装由新版本程序自己完成，不再带 PowerShell 脚本
        release_note = ROOT / "release/github" / f"RELEASE-v{release_version}.md"
        if not release_note.exists():
            release_note = ROOT / "docs" / f"RELEASE-v{release_version}.md"
        if not release_note.is_file() or not release_note.read_text(encoding="utf-8").strip():
            raise ValueError(f"缺少发布说明：{release_note.name}")
        shutil.copyfile(release_note, stage / updater.NOTES_FILE)
        package_data.append(("update-notes.md", "."))
    return package_data, heatmap_count, replay_counts


def check_source(stage, work, package_data):
    validation = work / "validation"
    # 只带构建清单中的资源，避免源码目录恰好有文件而掩盖漏打包。
    for source in stage.rglob("*.py"):
        target = validation / source.relative_to(stage)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for source, folder in package_data:
        src = stage / source
        dest = validation / folder
        if src.is_dir():
            shutil.copytree(src, dest)
        else:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest / src.name)
    public_resources.verify_resources(stage, validation, package_data)
    report = work / "smoke-report.json"
    subprocess.run([sys.executable, "-B", str(validation / "launcher.py"), "--self-test",
                    "--self-test-report", str(report)], cwd=validation, timeout=90, check=True)
    result = json.loads(report.read_text(encoding="utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true", help="只核验隔离源码和公开资源，不打包、不签名")
    parser.add_argument("--tag", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--version", help="发布版本号，例如 v1.0.0；省略时使用日期版本")
    parser.add_argument("--include-maps", action="store_true", help="附带已核验的公开地图（正式版本默认启用）")
    parser.add_argument("--source-smoke", action="store_true", help="在隔离的公开版源码副本中自检，避免启动临时 EXE")
    parser.add_argument("--light-base", help="从指定已发布版本的程序更新包生成轻量包，例如 v1.1.5")
    parser.add_argument("--heatmaps", type=Path, help="经审查的 WT-Heatmaps WebP 数据包")
    parser.add_argument("--output-dir", type=Path, help="构建产物目录，默认 release；轻量基线仍从 release 读取")
    args = parser.parse_args()
    if args.version and not re.fullmatch(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", args.version):
        parser.error("版本号格式应为 v1.0.0 或 1.0.0")
    release_version = args.version.removeprefix("v") if args.version else None
    if release_version and any(int(part) > 65535 for part in release_version.split(".")):
        parser.error("版本号每一段不能大于 65535")
    assert re.fullmatch(r"\d{8}", args.tag)
    assert os.name == "nt" and struct.calcsize("P") == 8, "请使用 Windows 64 位 Python 构建"
    tag = args.tag
    release = ROOT / "release"
    output_dir = args.output_dir.resolve() if args.output_dir else release
    if not args.check_only:
        output_dir.mkdir(parents=True, exist_ok=True)
    basename = f"WTMonitorTerminal-{'v' + release_version if release_version else tag}-Windows-x64"
    output = output_dir / f"{basename}.zip"
    update_output = output_dir / updater.asset_name("v" + release_version) if release_version else None
    target_tag = f"v{release_version}" if release_version else None
    light_output = None
    if args.light_base:
        base = updater.version_key(args.light_base)
        if not target_tag or not base or base >= updater.version_key(target_tag):
            parser.error("--light-base 必须是早于 --version 的正式版本")
        light_output = output_dir / updater.asset_name(target_tag, light=True)
    for file in (output, update_output, light_output):
        if not args.check_only and file and (file.exists() or file.with_suffix(".sha256").exists()):
            raise FileExistsError(f"不覆盖已有发布包或校验文件: {file.name}")
    prefix = "share-check-" if args.check_only else "share-build-"
    work = ROOT / ".tmp" / (prefix + tag + "-" + datetime.now().strftime("%H%M%S-%f"))
    stage = work / "source"
    stage.mkdir(parents=True)
    tokens = sensitive_tokens()
    maps = work / "public-maps"
    package_data, heatmap_count, replay_counts = prepare_public_source(stage, maps, release_version, args.heatmaps)
    if args.check_only:
        if args.light_base:
            verify_light_base(release / updater.asset_name(args.light_base))
        result = {"check_only": True, "maps": len(list(maps.iterdir())), "heatmaps": heatmap_count,
                  "replays": replay_counts, "version": target_tag, "light_base": args.light_base,
                  "smoke": check_source(stage, work, package_data)}
        (work / "check-only.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(work)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    year, month, day = int(tag[:4]), int(tag[4:6]), int(tag[6:])
    version = release_version or f"{year}.{month}.{day}"
    numeric_version = tuple(int(part) for part in version.split(".")) + (0,)
    version_info = f"""VSVersionInfo(ffi=FixedFileInfo(filevers={numeric_version},prodvers={numeric_version},mask=0x3f,flags=0,OS=0x40004,fileType=1,subtype=0,date=(0,0)),kids=[StringFileInfo([StringTable('080404B0',[StringStruct('CompanyName','WTMonitorTerminal'),StringStruct('FileDescription','War Thunder 战术终端'),StringStruct('FileVersion','{version}'),StringStruct('ProductVersion','{version}'),StringStruct('ProductName','WTMonitorTerminal'),StringStruct('OriginalFilename','WTMonitorTerminal.exe')])]),VarFileInfo([VarStruct('Translation',[2052,1200])])])"""
    (stage / "version_info.txt").write_text(version_info, encoding="utf-8")
    spec = """a=Analysis(['launcher.py'],pathex=[],binaries=[],datas=package_data,hiddenimports=['segno'],hookspath=[],runtime_hooks=[],excludes=['numpy','tkinter','unittest','pydoc_data','test','PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.QtMultimediaWidgets','PySide6.QtQuick','PySide6.QtQml','PySide6.Qt3DCore'],optimize=2,noarchive=False)
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='WTMonitorTerminal',console=False,debug=False,strip=False,upx=False,icon='assets/app.ico',version='version_info.txt')
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='WTMonitorTerminal')
"""
    (stage / "share.spec").write_text(f"package_data = {package_data!r}\n{spec}", encoding="utf-8")
    build_log = work / "build.log"
    # 只让打包器从 Python/Qt 与 Windows 标准目录解析 DLL。
    # 开发工具附加的 Poppler 等 PATH 可能含同名、导出符号不同的 ICU DLL。
    environment = os.environ.copy()
    windows = Path(os.environ.get("SystemRoot", "C:/Windows"))
    environment["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), sys.base_prefix,
                                           str(windows / "System32"), str(windows)))
    print("构建公开版（隔离目录，不使用个人配置）…", flush=True)
    with build_log.open("w", encoding="utf-8") as log:
        subprocess.run([sys.executable, "-m", "PyInstaller", "share.spec", "--noconfirm", "--clean",
                        "--distpath", str(work / "dist"), "--workpath", str(work / "build")],
                       cwd=stage, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
    payload = work / "dist/WTMonitorTerminal"
    # 配置另放一份到 exe 同级，接收者可直接编辑；包内默认配置同样经过清理。
    shutil.copyfile(stage / "config.yaml", payload / "config.yaml")
    # 自签名脚本位于完整便携包根目录。
    shutil.copyfile(ROOT / "assets" / SELF_SIGN_SCRIPT, payload / SELF_SIGN_SCRIPT)
    public_resources.verify_resources(stage, payload / "_internal", package_data)
    map_files = set()
    if args.include_maps or release_version:
        shutil.copytree(maps, payload / "data/maps")
        map_files = {Path("data/maps") / f.relative_to(maps) for f in maps.glob("*/*") if f.is_file()}
    map_count = sum(path.name == "base.png" for path in map_files)
    includes_sun_city_update = release_version in {"1.1.1", "1.1.2", "1.1.3", "1.1.4", "1.1.5", "1.1.6"}
    if includes_sun_city_update:
        from src.agent.bundled_maps import SCENE, SUN_CITY_SHA256, SUN_CITY_UPDATE

        map_path = Path("data/maps") / SCENE
        if map_path / "base.png" not in map_files:
            raise RuntimeError(f"v{release_version} requires the updated Sun City map. Build with --include-maps.")
        if hashlib.sha256((payload / map_path / "base.png").read_bytes()).hexdigest() != SUN_CITY_SHA256:
            raise RuntimeError("The public Sun City map does not match the audited v2.61 asset.")
        shutil.copytree(payload / map_path, payload / "_internal" / SUN_CITY_UPDATE)
    maps_note = (f"此包附带 {map_count} 张地图的底图、缩略图及可用的公开任务布局。"
                 if map_count else "首次使用时，程序会在本文件夹下生成自己的 data 目录。")
    sun_city_note = "更新也会替换已知的旧版日耀之城陆战底图。" if includes_sun_city_update else ""
    update_note = f"""软件更新
右侧昵称旁的“检查更新”会查找新版，程序启动后也会在后台检查一次。下载会同时使用 GitHub、GitHub 下载加速站和 Gitee，采用最先通过校验的更新包。下载就绪后点击“安装新版”并重启。
下载前显示新版改动，在线安装完成后再次提示并保存日志。右键点击“检查更新”即可回看。
新版有轻量包时优先尝试下载，并用校验通过的本机文件重建完整程序。如果轻量包下载或校验失败，会自动下载完整程序更新包。
在线更新保留 config.yaml、个人方案和地图库。{sun_city_note}完整地图库随完整包提供。
若从没有“检查更新”的旧版手动迁移：关闭两个版本，把新版完整包解压到新目录，然后将旧版的 data 和 config.yaml 复制到新目录。覆盖同名项目时选用旧版文件，先保留旧文件夹，确认新版读到方案后再整理。
如果修改过 config.yaml 中的 data_dir，请保留该设置，并一起迁移实际数据目录。

""" if release_version else ""
    instructions = f"""WTMonitorTerminal 战术终端 · 公开分享版 v{version}

使用方法
1. 把整个压缩包解压到一个可写的普通文件夹，保留 _internal 文件夹。
2. 双击 WTMonitorTerminal.exe，无需安装 Python。
3. 点击右上方“设置昵称”，填写自己的游戏昵称；保存后立即生效，以后可点“修改昵称”更改。
4. 游戏本地战术接口地址为 127.0.0.1:8111；程序会自动读取可用的数据。

地图与标点
在地图库选中陆战地图后可使用回放分析。自动读取内置匿名历史数据，用户自己的 data/replays.zip 优先。
按 Ctrl+Shift+I 批量导入标点方案，按 Ctrl+Shift+E 导出。分房统计依据已识别载具估算。
右侧可切换地图库、面板设置、地图显示和载具状态显示。
先新建标点方案；地图右键添加标点，Shift+左键快速加点，选中节点后 Shift+点击另一节点连线。
在“标点方案”中可绑定多个任务，也可复制分享码。导入时选地图、粘贴分享码、预览标点、路线和区域，再保存为新方案。
“绘制区域”可从圆心拖拽画圆，或依次点击三个圆周点画圆。多边形按 Enter 保存；三点画圆和多边形均可用 Backspace 撤回上一个点，Esc 取消。
右键已有标点可点选目标点连线。连接路线点时显示双尖括号，狙击点指向交战点时显示进攻箭头。
复制分享码可选汉字短码（WT5）或字母数字码。含图外圆心、大圆时字母数字码使用 WT4。接收方需使用支持对应格式的版本，新版也可读取 WT1、WT2、WT3。
地图会自动缓存，同底图自动合并，人工命名优先。没有实时对象时会明确显示缓存提示。
载具状态显示中可切换姿态仪样式；本局载具识别中可开启“高亮击毁过我的玩家”，标记持续到本局结束。

手机显示
电脑中点击“手机显示”并开启；电脑与手机连接同一局域网（网线或 Wi-Fi）后，用手机扫描面板中的二维码，或从下拉框选择地址在手机浏览器打开，无需开启热点。
支持地图、标点、轨迹和本局载具列表只读显示，双指缩放、拖动和自动重连。
手机和平板名单按“昵称、载具、击杀、状态”紧凑显示，点击玩家可展开本局载具明细。
右上角“全屏”可请求隐藏浏览器栏并切为横屏；不支持的浏览器会提示，iPhone/iPad可添加到主屏幕后打开。
镜像和全图在 1 倍时等比完整显示。可切换跟随玩家，在“⋯”菜单选择高清或流畅。
普通网络打不开时，请检查电脑的专用网络防火墙和路由器设备隔离；Windows 下选中普通局域网地址且手机显示运行时，可点击“允许局域网访问（管理员）”，手动确认 Windows 管理员提示。该操作仅允许专用网络本地子网访问当前程序 TCP 端口，规则会保留，不自动修改防火墙；换端口后需重新确认。
仅手机连接电脑移动热点时，选择面板中 192.168.137.1 的地址，并可点击“修复热点连接（管理员）”，允许 Windows 管理员确认后刷新手机页面。
热点修复只允许 192.168.137.0/24 热点网段访问当前手机显示端口，规则会保留；热点修复与局域网放行使用独立规则，互不修改，换端口后需再次确认。
默认未开启网络共享；无需向公网转发端口。

{update_note}可选自签名
可以在 PowerShell 中手动运行「{SELF_SIGN_SCRIPT}」，用当前 Windows 用户的证书为同目录的 WTMonitorTerminal.exe 写入自签名。
Windows 会分别检查证书信任和 SmartScreen 信誉，自签名后仍可能显示启动提示。

诊断
若终端能打开，点击「诊断」并选择「复制诊断报告」。若双击 EXE 打不开或闪退，把程序目录下的 logs 文件夹打包发送。
诊断报告和日志中用户目录显示为 ~，局域网地址会被隐去，不主动记录昵称和聊天内容；由用户自行查看后复制发送。

数据与隐私
{maps_note}
此包使用空白昵称和默认配置。个人方案、位置缓存、对局记录、日志和个人证书均排除在分享包之外。
联网评分默认关闭。启用后会向 ThunderSkill 查询已识别昵称。转发前请检查自己的 data 和改过的配置。
保留 _internal 和 licenses 文件夹。接收者可自行修改配置与个人数据，互不影响。
"""
    (payload / "使用说明.txt").write_text(instructions, encoding="utf-8-sig")
    licenses = payload / "licenses"
    licenses.mkdir()
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python-LICENSE.txt")
    components = []
    for name in ("PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6", "httpx", "httpcore",
                 "PyYAML", "certifi", "anyio", "idna", "h11", "typing_extensions", "Pillow", "numpy", "segno",
                 "winrt-runtime", "winrt-Windows.System", "winrt-Windows.Foundation",
                 "winrt-Windows.Foundation.Collections", "winrt-Windows.Storage.Streams"):
        dist = distribution(name)
        components.append(f"{name} {dist.version}")
        for file in dist.files or []:
            if any(term in file.name.lower() for term in ("license", "copying", "notice")):
                source = Path(dist.locate_file(file))
                if source.is_file():
                    destination = licenses / name / file.name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)
    (licenses / "components.txt").write_text("\n".join(components) + "\n", encoding="utf-8")
    print("检查文件白名单、内嵌 Python 代码和个人信息…", flush=True)
    privacy = audit(payload, work, tokens, map_files)
    # 自检在副本中执行，不让测试创建的 data 或配置污染可分享文件夹。
    if args.source_smoke:
        smoke = check_source(stage, work, package_data)
    else:
        validation = work / "validation"
        shutil.copytree(payload, validation)
        smoke_report = work / "smoke-report.json"
        subprocess.run([str(validation / "WTMonitorTerminal.exe"), "--self-test",
                        "--self-test-report", str(smoke_report)], cwd=validation, timeout=90, check=True)
        smoke = json.loads(smoke_report.read_text(encoding="utf-8"))
        if not smoke.get("ok"):
            raise RuntimeError(smoke)
    smoke["execution"] = "staged_source" if args.source_smoke else "packaged_exe"
    # 确认待发副本没有在验证过程中创建任何个人数据。
    privacy = audit(payload, work, tokens, map_files)
    if light_output:
        light_zip = work / light_output.name
        app_resources = set()
        for source, directory in package_data:
            path = stage / source
            target = Path("_internal") / directory
            if path.is_dir():
                app_resources.update((target / file.relative_to(path)).as_posix()
                                     for file in path.rglob("*") if file.is_file())
            else:
                app_resources.add((target / path.name).as_posix())
        app_resources.discard((Path("_internal") / BUNDLED_HEATMAP_PACK).as_posix())
        app_resources.update(name for name in program_files(payload) if name.startswith("_internal/map-updates/"))
        light_details = build_light_archive(payload, release / updater.asset_name(args.light_base),
                                            args.light_base, target_tag, light_zip, app_resources)
    full_zip = work / output.name
    archive_payload(payload, full_zip)
    if update_output:
        update_zip = work / update_output.name
        archive_payload(payload, update_zip, program_only=True)
    if light_output and light_zip.stat().st_size >= update_zip.stat().st_size:
        raise RuntimeError("轻量更新包体积未小于完整程序更新包")
    report = {**save_archive(full_zip, output), "version": version,
              "privacy": privacy, "smoke_test": smoke, "replays": replay_counts, "bundled_maps": map_count, "bundled_heatmaps": heatmap_count}
    if update_output:
        report["program_update"] = save_archive(update_zip, update_output)
    if light_output:
        report["light_update"] = {**save_archive(light_zip, light_output), **light_details}
    (output_dir / f"{basename}-validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
