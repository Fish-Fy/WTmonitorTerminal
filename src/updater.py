"""Download a verified program-only release and hand off replacement on Windows."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import hashlib
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from threading import Event, Lock, Thread
import time
from zipfile import BadZipFile, ZipFile

import httpx

from .external_process import start_system_program
from .i18n import language, tr

log = logging.getLogger("wt.update")
WORK_PREFIX = "wt-update-"

REPOSITORY = "Fish-Fy/WTmonitorTerminal"
RELEASE_URL = f"https://github.com/{REPOSITORY}/releases/latest"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
GITEE_REPO = "FishFy/WTMonitorTerminal"
GH_PROXY = "https://gh-proxy.org"
QUARK_URL = "https://pan.quark.cn/s/d0b76f323948"
EXE = "WTMonitorTerminal.exe"
UNITS = (EXE, "_internal", "licenses", "使用说明.txt")
VERSION_FILE = "update-version.txt"
NOTES_FILE = "update-notes.md"
HISTORY_DIR = "update_history"
NO_NOTES = "本版暂无更新说明。"
MAX_NOTES = 32000
MAX_ZIP = 512 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
LIGHT_MANIFEST = "WTMonitorTerminal/light-update.json"
MAX_LIGHT_MANIFEST = 1024 * 1024
VERSION = re.compile(r"v(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")


class UpdateError(Exception):
    pass


class UpdateCancelled(UpdateError):
    pass


class LocalReuseError(UpdateError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Release:
    tag: str
    url: str
    size: int
    sha256: str
    notes: str = ""
    light: Release | None = None

    @property
    def page(self):
        return f"https://github.com/{REPOSITORY}/releases/tag/{self.tag}"


def download_sources(release):
    name = release.url.rsplit("/", 1)[-1]
    suffix = f"/releases/download/{release.tag}/{name}"
    return {
        "GitHub": release.url,
        "GitHub 加速站": f"{GH_PROXY}/{release.url}",
        "Gitee": f"https://gitee.com/{GITEE_REPO}{suffix}",
    }


def version_key(tag):
    match = VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if match:
        parts = tuple(map(int, match.groups()))
        if all(part <= 65535 for part in parts):
            return parts
    return None


def read_version(resources):
    try:
        version = (resources / VERSION_FILE).read_text(encoding="ascii").strip()
        return version if version_key(version) else None
    except (OSError, ValueError):
        return None


def asset_name(tag, *, light=False):
    variant = "Light-Update" if light else "Update"
    return f"WTMonitorTerminal-{tag}-{variant}-Windows-x64.zip"


def release_asset(assets, tag, notes, *, light=False):
    name = asset_name(tag, light=light)
    asset = next((item for item in assets if item.get("name") == name), {})
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"
    size = asset.get("size")
    digest = asset.get("digest")
    if (asset.get("state") == "uploaded" and asset.get("browser_download_url") == url
            and type(size) is int and 0 < size <= MAX_ZIP
            and isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        return Release(tag, url, size, digest[7:], notes)


def identify_release(metadata, current):
    if metadata.get("draft") or metadata.get("prerelease"):
        return None
    tag = metadata.get("tag_name")
    latest = version_key(tag)
    installed = version_key(current)
    if latest is None or installed is None or latest <= installed:
        return None
    notes = metadata.get("body")
    notes = notes[:MAX_NOTES].strip() if isinstance(notes, str) else ""
    assets = [item for item in metadata.get("assets", []) if isinstance(item, dict)]
    full = release_asset(assets, tag, notes)
    if not full:
        raise UpdateError(tr("{0} 已发布，暂时没有可验证的在线更新包。", tag))
    light = release_asset(assets, tag, notes, light=True)
    if light and light.size < full.size:
        return Release(full.tag, full.url, full.size, full.sha256, full.notes, light)
    return full


def read_notes(path):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            return stream.read(MAX_NOTES).strip()
    except (OSError, UnicodeError):
        return ""


def record_update(data_root, version, notes):
    from .agent.mapimg import atomic_write

    if version_key(version) is None:
        raise ValueError("Invalid version for update history")
    installed_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    entry = f"已安装 {version} · {installed_at}\n\n{notes}\n"
    atomic_write(data_root / HISTORY_DIR / f"{version}.md", entry.encode("utf-8"))


def history_notes(data_root):
    entries = {}
    for path in (data_root / HISTORY_DIR).glob("v*.md"):
        if version_key(path.stem) and (entry := read_notes(path)):
            entries[path.stem] = entry
    return entries


def check_latest(client, current):
    release = _from_release_feeds(client, lambda metadata: identify_release(metadata, current))
    if release:
        log.info("发现新版 %s（当前 %s，完整包 %.1f MiB%s）", release.tag, current, release.size / 1024**2,
                 f"，轻量包 {release.light.size / 1024**2:.1f} MiB" if release.light else "")
    else:
        log.info("检查更新：当前 %s 已是最新", current)
    return release


def latest_release_notes(client):
    def read_metadata(metadata):
        if metadata.get("draft") or metadata.get("prerelease"):
            raise ValueError("Expected a public stable release")
        notes = metadata.get("body")
        return metadata["tag_name"], notes[:MAX_NOTES].strip() if isinstance(notes, str) else ""

    return _from_release_feeds(client, read_metadata)


def _from_release_feeds(client, read_metadata):
    gitee_feed = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/contents/update-manifest.json"
    for feed in (API_URL, gitee_feed):
        try:
            reply = client.get(feed, headers={"Accept": "application/json"}, follow_redirects=False)
            reply.raise_for_status()
            metadata = reply.json()
            if feed == gitee_feed:
                metadata = json.loads(base64.b64decode(metadata["content"]))
            if not isinstance(metadata, dict) or not version_key(metadata.get("tag_name")):
                raise ValueError("invalid tag")
            return read_metadata(metadata)
        except (httpx.HTTPError, UpdateError, ValueError, AttributeError, KeyError, TypeError) as error:
            log.warning("读取版本信息失败（%s）：%s", "GitHub" if feed == API_URL else "Gitee",
                        f"{type(error).__name__} {error}"[:300])
            if feed == gitee_feed:
                raise UpdateError(tr("无法从官方发布源取得可验证的版本信息。")) from error


def check_cancel(cancel):
    if cancel.is_set():
        raise UpdateCancelled()


def allowed_redirect(source, url):
    if url.scheme != "https" or url.port not in (None, 443) or url.userinfo:
        return False
    github = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
              "github-releases.githubusercontent.com"}
    if source == "GitHub 加速站":
        return url.host == httpx.URL(GH_PROXY).host or url.host in github
    if source == "Gitee":
        return url.host == "gitee.com" or url.host.endswith(".gitee.com")
    return url.host in github


def download_one(client, release, source, url, target, check, progress):
    checksum = hashlib.sha256()
    seen = 0
    for _ in range(5):
        check()
        with client.stream("GET", url, follow_redirects=False) as reply:
            if reply.is_redirect:
                url = reply.url.join(reply.headers.get("location", ""))
                if not allowed_redirect(source, url):
                    raise UpdateError(tr("更新下载跳转地址无效。"))
                continue
            reply.raise_for_status()
            with target.open("xb") as out:
                for chunk in reply.iter_bytes():
                    check()
                    seen += len(chunk)
                    if seen > release.size:
                        raise UpdateError(tr("下载大小与发布记录不一致。"))
                    out.write(chunk)
                    checksum.update(chunk)
                    progress(seen)
            break
    else:
        raise UpdateError(tr("更新下载跳转次数过多。"))
    if seen != release.size or checksum.hexdigest() != release.sha256:
        raise UpdateError(tr("更新包 SHA-256 校验失败。"))


def download(client, release, target, cancel, progress):
    sources = download_sources(release)
    stop = Event()
    lock = Lock()
    percent = -1

    def check():
        check_cancel(cancel)
        check_cancel(stop)

    def report(seen):
        nonlocal percent
        with lock:
            verified_pending = min(seen, release.size - 1)
            current = verified_pending * 100 // release.size
            if current > percent and not stop.is_set():
                percent = current
                progress(verified_pending, release.size)

    check()
    errors = []
    with tempfile.TemporaryDirectory(prefix="mirrors-", dir=target.parent) as directory:
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            tasks = {}
            for index, (source, url) in enumerate(sources.items()):
                part = Path(directory) / f"{index}.part"
                task = pool.submit(download_one, client, release, source, url, part, check, report)
                tasks[task] = source, part
            try:
                for task in as_completed(tasks):
                    check_cancel(cancel)
                    source, part = tasks[task]
                    try:
                        task.result()
                    except (httpx.HTTPError, UpdateError, OSError) as error:
                        errors.append(f"{tr(source)}: {error}")
                        if not stop.is_set():
                            log.warning("下载线路失败（%s）：%s", source, f"{type(error).__name__} {error}"[:300])
                        continue
                    stop.set()
                    log.info("下载完成并通过 SHA-256 校验（线路：%s，%.1f MiB）", source, release.size / 1024**2)
                    winner = part
                    break
                else:
                    raise UpdateError(tr("所有更新线路均失败。") + "\n" + "\n".join(errors))
            finally:
                stop.set()
        check_cancel(cancel)
        winner.rename(target)
        progress(release.size, release.size)


def register_program_file(parts, canonical, files):
    if (not parts or parts[0] not in UNITS
            or (len(parts) > 1 and parts[0] not in {"_internal", "licenses"})
            or any(not part or part in {".", ".."} or part.endswith((".", " "))
                   or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                   or PureWindowsPath(part).is_reserved() for part in parts)):
        raise UpdateError(tr("更新包中有不允许的文件路径。"))
    for depth in range(1, len(parts) + 1):
        prefix = "/".join(parts[:depth])
        key = prefix.casefold()
        if canonical.setdefault(key, prefix) != prefix or key in files:
            raise UpdateError(tr("更新包有重名或冲突的文件。"))
    files.add(key)


def copy_verified_local(root, parts, target, size, digest, cancel):
    path = root
    for index, part in enumerate(parts):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError as error:
            raise LocalReuseError("local-file-missing", "The installed program file is missing.") from error
        expected_type = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expected_type(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise LocalReuseError("local-file-invalid", "The installed program file is not a regular file on this path.")
    if info.st_size != size:
        raise LocalReuseError("local-file-size", "The installed program file has changed.")
    checksum = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    seen = 0
    with path.open("rb") as source, target.open("xb") as out:
        while chunk := source.read(1024 * 1024):
            check_cancel(cancel)
            seen += len(chunk)
            if seen > size:
                raise LocalReuseError("local-file-size", "The installed program file has changed.")
            checksum.update(chunk)
            out.write(chunk)
    if seen != size or checksum.hexdigest() != digest:
        raise LocalReuseError("local-file-checksum", "The installed program file checksum does not match.")


def read_light_manifest(archive):
    entries = [entry for entry in archive.infolist() if entry.filename == LIGHT_MANIFEST]
    if len(entries) != 1 or entries[0].file_size > MAX_LIGHT_MANIFEST or entries[0].flag_bits & 1:
        raise UpdateError("The lightweight update manifest is invalid.")
    manifest = json.loads(archive.read(entries[0]))
    if (not isinstance(manifest, dict) or manifest.get("format") != 1
            or not isinstance(manifest.get("reuse"), dict) or not manifest["reuse"]):
        raise UpdateError("The lightweight update manifest is invalid.")
    return manifest["reuse"]


def extract_update(package, stage, tag, cancel, *, installed=None):
    stage.mkdir()
    total = 0
    canonical = {}
    files = set()
    with ZipFile(package) as archive:
        reuse = read_light_manifest(archive) if installed is not None else {}
        for name, info in reuse.items():
            check_cancel(cancel)
            parts = name.split("/")
            if (parts[0] not in {"_internal", "licenses"} or len(parts) < 2
                    or not isinstance(info, list) or len(info) != 2
                    or type(info[0]) is not int or not 0 <= info[0] <= MAX_UNPACKED
                    or not isinstance(info[1], str) or not re.fullmatch(r"[0-9a-f]{64}", info[1])):
                raise UpdateError("The lightweight update manifest is invalid.")
            register_program_file(parts, canonical, files)
            total += info[0]
            if total > MAX_UNPACKED:
                raise UpdateError(tr("更新包解压大小超过限制。"))
        for entry in archive.infolist():
            check_cancel(cancel)
            if installed is not None and entry.filename == LIGHT_MANIFEST:
                continue
            parts = entry.filename.split("/")
            attrs = entry.external_attr
            if (len(parts) < 2 or parts[0] != "WTMonitorTerminal" or entry.flag_bits & 1
                    or entry.is_dir() or attrs & 0x410 or stat.S_IFMT(attrs >> 16) not in (0, stat.S_IFREG)):
                raise UpdateError(tr("更新包中有不允许的文件路径。"))
            register_program_file(parts[1:], canonical, files)
            total += entry.file_size
            if total > MAX_UNPACKED:
                raise UpdateError(tr("更新包解压大小超过限制。"))
            destination = stage.joinpath(*parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, destination.open("xb") as out:
                shutil.copyfileobj(source, out)
        for name, (size, digest) in reuse.items():
            parts = name.split("/")
            copy_verified_local(installed, parts, stage.joinpath(*parts), size, digest, cancel)
    if (not (stage / EXE).is_file() or not (stage / "licenses").is_dir()
            or not (stage / UNITS[-1]).is_file() or read_version(stage / "_internal") != tag):
        raise UpdateError(tr("更新包程序文件不完整，或内部版本号不符。"))


def ensure_install_root(root, data_root):
    if not (root / EXE).is_file() or not (root / "_internal").is_dir():
        raise UpdateError(tr("找不到完整的便携版程序目录。"))
    data_root = data_root.resolve()
    for name in UNITS:
        part = root / name
        target = part.resolve()
        if (part.is_symlink() or part.is_junction() or target == data_root
                or target.is_relative_to(data_root) or data_root.is_relative_to(target)):
            raise UpdateError(tr("程序文件与个人数据的位置有重叠，无法安全地自动更新。"))


def _update_error_reason(error):
    if isinstance(error, LocalReuseError):
        return error.reason
    if isinstance(error, OSError):
        return "os-error"
    if isinstance(error, (BadZipFile, ValueError, NotImplementedError)):
        return "invalid-package"
    return "update-error" if isinstance(error, UpdateError) else "other-error"


def prepare(client, release, root, data_root, cancel, progress):
    version = release.tag
    phase = "preflight"
    mode = "light" if release.light else "full"
    work = None
    log.info("开始准备更新 %s（%s）", version, "轻量更新优先" if release.light else "完整更新")
    try:
        ensure_install_root(root, data_root)
        if shutil.disk_usage(root).free < 4 * release.size:
            raise UpdateError(tr("程序所在磁盘的可用空间不足。"))
        phase = "workspace"
        # 普通目录名（不以点号开头）：隐藏风格的临时目录是杀毒软件的可疑特征之一
        work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX, dir=root))
        stage = work / "stage"
        package = work / "download.zip"
        if release.light:
            try:
                phase = "light-download"
                download(client, release.light, package, cancel, progress)
                phase = "light-rebuild"
                progress(0, 0)
                extract_update(package, stage, release.tag, cancel, installed=root)
            except UpdateCancelled:
                raise
            except (OSError, UpdateError, ValueError, BadZipFile, NotImplementedError) as error:
                log.warning("轻量更新不可用（阶段 %s，原因 %s），改用完整更新：%s", phase,
                            _update_error_reason(error), f"{type(error).__name__} {error}"[:300])
                package.unlink(missing_ok=True)
                if stage.exists():
                    shutil.rmtree(stage)
        if not stage.exists():
            mode, phase = "full", "full-download"
            progress(0, release.size)
            download(client, release, package, cancel, progress)
            phase = "full-extract"
            progress(0, 0)
            extract_update(package, stage, release.tag, cancel)
        phase = "finalize"
        if release.notes:
            (work / NOTES_FILE).write_text(release.notes, encoding="utf-8")
        package.unlink()
        check_cancel(cancel)
        log.info("更新 %s 已解压并校验（%s），等待用户确认安装", version, "轻量" if mode == "light" else "完整")
        return work
    except BaseException as error:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if isinstance(error, UpdateCancelled):
            log.info("用户取消了更新下载")
        elif isinstance(error, Exception):
            log.warning("准备更新失败（阶段 %s，原因 %s）：%s", phase, _update_error_reason(error),
                        f"{type(error).__name__} {error}"[:300])
        raise


def launch_installer(work, resources=None, *, parent_pid=None):
    """启动已通过 SHA-256 校验的新版本程序，由它等本进程退出后完成替换（见 update_finish）。

    不再经 PowerShell 执行编码脚本：那种做法会被杀毒软件的行为检测当成木马。
    安装路径不由新包决定：新版本只认 WT_UPDATE_WORK 的上一级目录，并校验自己就在 work/stage 里。
    """
    from .update_finish import FINISH_FLAG

    helper = work / "stage" / EXE
    if not helper.is_file():
        raise UpdateError(tr("更新包程序文件不完整，或内部版本号不符。"))
    log.info("启动新版本完成安装")
    return start_system_program(
        [str(helper), FINISH_FLAG], cwd=work.parent, hidden=False,
        environment={"WT_UPDATE_PARENT": str(parent_pid if parent_pid is not None else os.getpid()),
                     "WT_UPDATE_WORK": str(work), "WT_UPDATE_LANG": language()},
    )


def _remove_finished_work(work, wait_seconds=90.0):
    """新版本写 done 后退出；它退出前 stage 里的文件仍被占用，所以重试删除。"""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if (work / "done").is_file():
            try:
                shutil.rmtree(work)
                log.info("已清理更新临时目录")
                return
            except OSError:
                pass
        time.sleep(0.5)
    log.warning("更新临时目录未能清理：%s", work.name)


def cleanup_finished_updates(root, *, current=None, wait_seconds=30.0):
    """清理已结束（有 done 标记）的更新临时目录。没有 done 的保留：可能是回滚失败留下的旧版本备份。

    刚回滚重启时，安装进程可能还没退出、仍占用 stage 里的文件，所以重试一会儿。
    """
    deadline = time.monotonic() + wait_seconds
    while True:
        pending = [work for work in root.glob(WORK_PREFIX + "*")
                   if work != current and work.is_dir() and (work / "done").is_file()]
        for work in list(pending):
            try:
                shutil.rmtree(work)
                log.info("已清理更新临时目录：%s", work.name)
                pending.remove(work)
            except OSError:
                pass
        if not pending or time.monotonic() > deadline:
            for work in pending:
                log.warning("更新临时目录未能清理：%s", work.name)
            return
        time.sleep(1.0)


def mark_started():
    """Signal the installer and return the notes for this restart, if it was an update."""
    ready = os.environ.pop("WT_UPDATE_READY", "")
    if not ready:
        return None
    signal = Path(ready)
    notes = read_notes(signal.with_name(NOTES_FILE))
    try:
        signal.touch(exist_ok=False)
    except OSError:
        log.warning("无法通知更新程序：新版本已启动")
        return None
    log.info("更新完成：新版本已启动")
    if signal.parent.name.startswith(WORK_PREFIX):
        Thread(target=_remove_finished_work, args=(signal.parent,), name="update-cleanup", daemon=True).start()
    return notes
