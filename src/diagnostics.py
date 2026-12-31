"""运行日志、未捕获异常兜底与启动资源自检。

日志目录：程序目录下的 logs/（不可写时依次改用 %LOCALAPPDATA%/WTMonitorTerminal/logs、系统临时目录）

    wtmonitor.log  总日志：INFO 及以上
    errors.log     只有 WARNING / ERROR / CRITICAL，查问题先看这个
    crash.log      faulthandler 输出：Python 或 Qt 底层直接闪退时的调用栈

存储上限由 config.yaml 的 logging 段决定（默认单文件 2 MB、保留 5 份、crash.log 1 MB），
见 config.LogCfg / LOG_LIMITS。启动时先按默认值开始记录，读到配置后由
apply_log_settings() 切换；设置界面保存后也调用它，立即生效、无需重启。

每行格式：

    时间 | 级别 | 会话号 | 线程 | 模块 | 内容

* 每次启动先写一行 ``==== 启动 ====``，同一次运行的所有行带同一个 6 位会话号，
  可以按会话号筛出某一次运行的完整记录。
* 启动自检的每一项都以 ``[自检]`` 开头，最后一行是汇总。
* 正常退出会写 ``==== 正常退出 ====``。下次启动时如果发现上次没有正常退出，
  会写一条 WARNING，提示可能是闪退或被强制结束。
* config.yaml 中 logging.debug: true，或设置环境变量 ``WT_DEBUG=1``，总日志额外记录 DEBUG。
* 多开：先启动的实例写上面三个文件；同时运行的其他实例各写一组
  ``wtmonitor-会话号.log / errors-会话号.log / crash-会话号.log``，互不抢文件，
  只保留最近 5 个这样的会话。
* 运行中每 5 分钟做一次粗检查（磁盘、日志目录、内存、轮询线程），出问题和恢复时各记一条，
  另外每小时记一行 ``[运行]`` 状态摘要，方便看内存走势。

Windows 下的筛选示例（在 logs 目录中执行）::

    findstr /C:"| ERROR" wtmonitor.log      只看错误
    findstr /C:"[自检]" wtmonitor.log        只看启动自检
    findstr /C:"[运行]" wtmonitor.log        只看运行中检查
    findstr /C:"| 3f9a2c |" wtmonitor.log   只看某一次运行

隐私：写入日志、诊断报告和 update.log 的文本统一经过 scrub()：用户主目录（含异常信息里
转义过的 ``C:\\Users\\名字`` 形式）显示为 ~，私有网段 IPv4 / 本地 IPv6 地址显示为 <局域网地址>。
crash.log 由 faulthandler 直接写入，无法实时过滤，在下次启动时补做一次同样的替换。
不主动记录聊天内容和昵称。

运行实例登记（供更新安装判断"同一程序目录还有没有终端在运行"）与日志文件选择分开：
每个实例在 ``程序目录/.instances/`` 下持有一个按进程号命名的锁文件，程序目录不可写时
改到 %LOCALAPPDATA% 或临时目录下按程序目录路径区分的子目录。
"""
from __future__ import annotations

import faulthandler
import hashlib
import importlib.util
import ipaddress
import logging
import logging.handlers
import math
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "WTMonitorTerminal"
LOG_DIR_NAME = "logs"
MAIN_LOG = "wtmonitor.log"
ERROR_LOG = "errors.log"
CRASH_LOG = "crash.log"
RUNNING_MARK = ".running"
INSTANCE_LOCK = ".instance.lock"      # 日志目录里的主日志锁：只决定写主日志还是按会话命名的日志
INSTANCE_DIR = ".instances"           # 程序目录里的运行实例登记
_KEEP_SECONDARY_SESSIONS = 5

_MB = 1024 * 1024
# 读到 config.yaml 之前使用的初始值，与 config.LogCfg 的默认值一致。
_BOOT_MAX_BYTES = 2 * _MB
_BOOT_BACKUPS = 5
_REPEAT_WINDOW = 60.0
_REPEAT_LIMIT = 3
_LOW_DISK_WARN = 500 * 1024 * 1024
_LOW_DISK_ERROR = 100 * 1024 * 1024

SESSION = uuid.uuid4().hex[:6]

log = logging.getLogger("wt.diagnostics")
startup_log = logging.getLogger("wt.startup")

_lock = threading.Lock()
_log_dir: Path | None = None
_crash_stream = None
_file_handlers: list[logging.handlers.RotatingFileHandler] = []
_console_handler: logging.Handler | None = None
_env_debug = os.environ.get("WT_DEBUG", "").strip() not in ("", "0")
_started_at = time.monotonic()
_instance_lock = None          # 持有到进程结束；拿不到说明同一个日志目录里已有实例在写主日志
_instance_registration = None  # 本实例在 .instances 里的锁文件，持有到进程结束
_last_checks: list = []        # 最近一次启动自检结果，供诊断报告使用
_previous_run_note = ""        # 上次运行是否异常退出
_secondary = False
_crash_name = CRASH_LOG
_exit_logged = False


# ---------------------------------------------------------------------------- 格式与过滤

def _home_patterns(home: str, case_insensitive: bool) -> list[re.Pattern]:
    """主目录的各种写法：原样、正斜杠、异常信息里 repr 出来的转义形式（C:\\\\Users\\\\名字）。

    Windows 路径不区分大小写：每种写法都按不区分大小写全局替换，同一行里大小写不同的几处都能换掉。
    """
    variants = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
    flags = re.IGNORECASE if case_insensitive else 0
    return [re.compile(re.escape(v), flags)
            for v in sorted((v for v in variants if len(v) > 3), key=len, reverse=True)]


_HOME_PATTERNS = _home_patterns(str(Path.home()), os.name == "nt")


def mask_path(text: str) -> str:
    """把用户主目录替换成 ~，避免日志里出现 Windows 用户名。"""
    for pattern in _HOME_PATTERNS:
        text = pattern.sub("~", text)
    return text


_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
# 私有网段、链路本地、运营商级 NAT / Tailscale（100.64/10）。不含 127.x 和 0.0.0.0：那两个是诊断需要的。
_PRIVATE_IPV4 = re.compile(
    rf"(?<!\d)(?<!\d\.)(?:10\.{_OCTET}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254"
    rf"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.{_OCTET}){{2}}(?!\.?\d)")
# IPv6 先按形状找候选（含压缩写法 fd00::、尾部单零组压缩 fd00:1:2:3:4:5:6::、带 %网卡 后缀），再交给 ipaddress 判断范围，
# 不靠正则硬写网段；时间 12:30:45 之类不是合法地址，会被 ipaddress 排除。
_IPV6_CANDIDATE = re.compile(r"(?<![0-9A-Za-z:.])(?:[0-9A-Fa-f]{0,4}:){2,8}[0-9A-Fa-f]{0,4}"
                             r"(?:%[0-9A-Za-z_.-]+)?(?![0-9A-Za-z:])")
LAN_PLACEHOLDER = "<局域网地址>"


def _mask_ipv6(match: re.Match) -> str:
    text = match.group(0)
    try:
        address = ipaddress.IPv6Address(text.split("%", 1)[0])
    except ValueError:
        return text
    if address.is_loopback or address.is_unspecified:
        return text                       # ::1、:: 是诊断需要的
    if address.is_link_local or address.is_site_local or address in _IPV6_ULA:
        return LAN_PLACEHOLDER
    return text


_IPV6_ULA = ipaddress.IPv6Network("fc00::/7")


def scrub(text: str) -> str:
    """对外输出（日志、诊断报告、update.log、crash.log）前统一脱敏：用户目录和局域网地址。"""
    text = mask_path(text)
    text = _PRIVATE_IPV4.sub(LAN_PLACEHOLDER, text)
    return _IPV6_CANDIDATE.sub(_mask_ipv6, text)


def host_label(host: str) -> str:
    """日志里显示的主机：本机和通配地址照原样，其余一律不写出来。"""
    text = str(host or "").strip()
    if text in ("", "0.0.0.0", "::", "localhost", "::1") or text.startswith("127."):
        return text or "（空）"
    return LAN_PLACEHOLDER


class MaskingFormatter(logging.Formatter):
    """输出整行（含异常调用栈）前做 scrub()。update.log 也用它。"""

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))


class _Formatter(MaskingFormatter):
    def __init__(self):
        super().__init__(
            "%(asctime)s.%(msecs)03d | %(levelname)-8s | %(session)s | %(threadName)s | %(name)s | "
            "%(message)s%(wt_note)s",
            "%Y-%m-%d %H:%M:%S",
        )


class _RecordFilter(logging.Filter):
    """给每条记录补上会话号，并压住刷屏：同一条消息 60 秒内只记前 3 次。

    被省略的次数会附在窗口结束后的下一条同样消息后面。
    多个 handler 共用这一个实例，判定结果缓存在 record 上，保证每条记录只计数一次。
    """

    def __init__(self):
        super().__init__()
        self._seen: dict[tuple, list] = {}
        self._mutex = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        decided = getattr(record, "_wt_keep", None)
        if decided is not None:
            return decided
        record.session = SESSION
        record.wt_note = ""
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        key = (record.name, record.levelno, message[:300])
        now = time.monotonic()
        with self._mutex:
            entry = self._seen.get(key)
            if entry is None or now - entry[0] > _REPEAT_WINDOW:
                dropped = entry[2] if entry else 0
                self._seen[key] = [now, 1, 0]
                if dropped:
                    record.wt_note = f"（上一分钟内另有 {dropped} 次相同消息已省略）"
                keep = True
            elif entry[1] < _REPEAT_LIMIT:
                entry[1] += 1
                keep = True
            else:
                entry[2] += 1
                keep = False
            if len(self._seen) > 2000:
                self._seen = {k: v for k, v in self._seen.items() if now - v[0] <= _REPEAT_WINDOW}
        record._wt_keep = keep
        return keep


# ---------------------------------------------------------------------------- 初始化

_write_failures = 0


class _FileHandler(logging.handlers.RotatingFileHandler):
    """写失败时只计数（由运行中检查报告），不往没有控制台的 exe 的 stderr 打印。"""

    def handleError(self, record: logging.LogRecord) -> None:
        global _write_failures
        _write_failures += 1
        if sys.stderr is not None:
            super().handleError(record)


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".probe-{SESSION}"
        probe.write_bytes(b"ok")
        probe.unlink()
        return True
    except OSError:
        return False


def _log_dir_candidates(root: Path) -> list[Path]:
    candidates = [root / LOG_DIR_NAME]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / APP_NAME / LOG_DIR_NAME)
    candidates.append(Path(tempfile.gettempdir()) / f"{APP_NAME}-{LOG_DIR_NAME}")
    return candidates


def _choose_log_dir(root: Path) -> tuple[Path | None, bool]:
    for index, candidate in enumerate(_log_dir_candidates(root)):
        if _writable_dir(candidate):
            return candidate, index > 0
    return None, True


def _lock_handle(handle) -> None:
    """独占锁住已打开文件的第一个字节（不阻塞）；已被别的句柄锁住时抛 OSError。"""
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _lock_file(path: Path):
    """打开（不存在就创建）并锁住 path，返回句柄。打不开或已被锁住都抛 OSError。"""
    handle = open(path, "a+b")
    try:
        _lock_handle(handle)
    except OSError:
        handle.close()
        raise
    return handle


def _unlock_close(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    handle.close()


def _held_by_other(path: Path) -> bool:
    """path 是否正被某个句柄锁着（本进程的其他句柄也算）。文件不存在或打不开按"没锁"处理。"""
    try:
        handle = open(path, "r+b")
    except OSError:
        return False
    try:
        _lock_handle(handle)
    except OSError:
        handle.close()
        return True
    _unlock_close(handle)
    return False


def _try_instance_lock(directory: Path) -> tuple[bool, object | None]:
    """在日志目录里拿主日志锁。返回 (是否写主日志, 锁句柄)。

    这把锁只决定日志文件名，不用于判断有没有实例在运行（见 register_instance）。
    锁文件打不开时按主日志处理。
    """
    try:
        handle = open(directory / INSTANCE_LOCK, "a+b")
    except OSError:
        return True, None
    try:
        _lock_handle(handle)
    except OSError:
        handle.close()
        return False, None
    return True, handle


# ---------------------------------------------------------------- 运行实例登记（更新安装用）

def _instance_dirs(root: Path) -> list[Path]:
    """本程序目录的实例登记位置：程序目录优先，不可写时用按程序目录路径区分的用户/临时目录。"""
    try:
        key = os.path.normcase(str(Path(root).resolve()))
    except OSError:
        key = os.path.normcase(os.path.abspath(root))
    digest = hashlib.sha1(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    directories = [Path(root) / INSTANCE_DIR]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        directories.append(Path(local) / APP_NAME / "instances" / digest)
    directories.append(Path(tempfile.gettempdir()) / f"{APP_NAME}-instances" / digest)
    return directories


def update_in_progress(root: Path) -> bool:
    """程序目录里是否有更新正在安装（安装程序持有 .wt-update.lock）。"""
    from .update_finish import LOCK_FILE
    return _held_by_other(Path(root) / LOCK_FILE)


def register_instance(root: Path) -> bool:
    """登记本实例（锁持有到进程结束），让更新安装能看到所有仍在运行的终端。

    返回 False 表示这个程序目录正在安装更新，本实例应直接退出：
    安装程序先拿更新锁、再检查实例；这里先登记、再检查更新锁，两边总有一边能看到对方。
    由安装程序自己启动的新版本（或回滚后的旧版本）带 WT_UPDATE_LAUNCH，不受这条限制。
    """
    global _instance_registration
    launched_by_installer = os.environ.pop("WT_UPDATE_LAUNCH", "") == "1"
    if _instance_registration is None:
        for directory in _instance_dirs(root):
            try:
                directory.mkdir(parents=True, exist_ok=True)
                _instance_registration = _lock_file(directory / f"{os.getpid()}-{SESSION}.lock")
                break
            except OSError:
                continue
        else:
            log.warning("无法登记运行实例：更新安装时检测不到本终端")
    if not launched_by_installer and update_in_progress(root):
        release_instance()
        log.warning("程序目录正在安装更新，本次启动取消")
        return False
    return True


def release_instance() -> None:
    global _instance_registration
    handle, _instance_registration = _instance_registration, None
    if handle is None:
        return
    path = Path(handle.name)
    _unlock_close(handle)
    try:
        path.unlink()
    except OSError:
        pass


def instance_running(root: Path, exclude_pid: int | None = None) -> bool:
    """同一程序目录是否还有终端在运行（看 .instances 里还被锁着的登记文件，不枚举进程）。

    每个实例各持一把锁，主实例先退出不影响检测其他实例；不同程序目录互不干扰。
    exclude_pid 用于更新安装器跳过仍在运行的父进程登记（它自己的窗口还没关）。
    顺手删掉进程已结束留下的登记文件。
    """
    for directory in _instance_dirs(root):
        try:
            entries = sorted(directory.glob("*.lock"))
        except OSError:
            continue
        for path in entries:
            if exclude_pid is not None and path.name.startswith(f"{exclude_pid}-"):
                continue                                  # 父进程还在跑，不能算"其他实例"
            if _held_by_other(path):
                return True
            try:
                path.unlink()
            except OSError:
                pass
    return False


def _session_log_name(name: str) -> str:
    stem, dot, ext = name.partition(".")
    return f"{stem}-{SESSION}{dot}{ext}"


def _prune_secondary_logs(directory: Path, keep: int = _KEEP_SECONDARY_SESSIONS) -> int:
    """多开留下的按会话命名的日志只保留最近 keep 个会话；仍在写的文件删不掉就跳过。"""
    sessions: dict[str, float] = {}
    files: dict[str, list[Path]] = {}
    for prefix in ("wtmonitor-", "errors-", "crash-"):
        for path in directory.glob(prefix + "*.log*"):
            session = path.name[len(prefix):].split(".", 1)[0]
            if len(session) != 6 or session == SESSION:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            sessions[session] = max(sessions.get(session, 0.0), mtime)
            files.setdefault(session, []).append(path)
    removed = 0
    for session in sorted(sessions, key=sessions.get, reverse=True)[keep:]:
        for path in files[session]:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _open_log_files(directory: Path, debug: bool):
    """在一个目录里拿主日志锁并打开两个日志文件。返回 (handlers, 锁句柄, 是否主日志)；任何一步失败都撤回并返回 None。"""
    if not _writable_dir(directory):
        return None
    primary, lock = _try_instance_lock(directory)
    names = (MAIN_LOG, ERROR_LOG) if primary else (_session_log_name(MAIN_LOG), _session_log_name(ERROR_LOG))
    handlers: list[logging.handlers.RotatingFileHandler] = []
    try:
        for name, level in zip(names, (logging.DEBUG if debug else logging.INFO, logging.WARNING)):
            handler = _FileHandler(directory / name, maxBytes=_BOOT_MAX_BYTES, backupCount=_BOOT_BACKUPS,
                                   encoding="utf-8")
            handler.setLevel(level)
            handlers.append(handler)
    except OSError:
        for handler in handlers:
            handler.close()
        if lock is not None:
            _unlock_close(lock)
        return None
    return handlers, lock, primary


def _scrub_crash_logs(directory: Path, limit_bytes: int = 8 * _MB) -> None:
    """faulthandler 直接写文件、不经过格式化器：启动时把已有的 crash*.log 补做一次脱敏。"""
    try:
        paths = list(directory.glob("crash*.log*"))
    except OSError:
        return
    for path in paths:
        try:
            if path.stat().st_size > limit_bytes:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            cleaned = scrub(text)
            if cleaned != text:
                path.write_text(cleaned, encoding="utf-8")
        except OSError:
            continue


def is_secondary_instance() -> bool:
    return _secondary


def log_dir() -> Path | None:
    return _log_dir


def setup_logging(root: Path) -> Path | None:
    """尽早调用（在导入界面和业务模块之前）。可重复调用，只生效一次。"""
    global _log_dir, _console_handler, _secondary, _crash_name, _instance_lock, _previous_run_note
    with _lock:
        if _log_dir is not None:
            return _log_dir
        debug = _env_debug
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG if debug else logging.INFO)
        record_filter = _RecordFilter()
        formatter = _Formatter()

        # 每个候选目录完整试一遍：可写、拿主日志锁、真正打开两个日志文件。
        # 日志文件被别的程序独占（杀软、编辑器）时换下一个目录，都不行就只输出到控制台，不阻断启动。
        directory, fallback, skipped = None, False, []
        main_name = MAIN_LOG
        for index, candidate in enumerate(_log_dir_candidates(root)):
            opened = _open_log_files(candidate, debug)
            if opened is None:
                skipped.append(candidate)
                continue
            handlers, lock, primary = opened
            directory, fallback = candidate, index > 0
            _instance_lock = lock
            if not primary:
                _secondary = True
                _crash_name = _session_log_name(CRASH_LOG)
            main_name = Path(handlers[0].baseFilename).name
            for handler in handlers:
                handler.addFilter(record_filter)
                handler.setFormatter(formatter)
                root_logger.addHandler(handler)
            _file_handlers[:] = handlers
            break
        pruned = _prune_secondary_logs(directory) if directory is not None else 0
        if directory is not None:
            _scrub_crash_logs(directory)

        # 源码运行（启动终端.bat）时控制台还在：WARNING 以上同时打到控制台。
        if sys.stderr is not None:
            console = logging.StreamHandler()
            console.setLevel(logging.DEBUG if debug else logging.WARNING)
            console.addFilter(record_filter)
            console.setFormatter(formatter)
            root_logger.addHandler(console)
            _console_handler = console

        # httpx 每个请求都打一条 INFO，轮询下每秒几十条，必须压掉。
        for noisy in ("httpx", "httpcore", "asyncio", "PIL"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

        _log_dir = directory
        _install_hooks()
        # 次实例不碰 .running：那是主实例的闪退判据。
        previous = "" if _secondary else _check_previous_run(directory)
        _previous_run_note = previous
        _enable_faulthandler(directory)

    log.info("==== 启动 %s ====", APP_NAME)
    if directory is None:
        log.error("没有可写的日志目录，本次运行只能输出到控制台")
    elif fallback:
        log.warning("%s 无法写入日志（目录不可写或日志文件被占用），日志改存到 %s",
                    ", ".join(str(path) for path in skipped), directory)
    if _secondary:
        log.warning("同一日志目录中已有另一个实例在运行（多开），本实例日志单独写入 %s", main_name)
    if pruned:
        log.info("已清理 %d 个旧的多开会话日志文件", pruned)
    if debug:
        log.info("环境变量 WT_DEBUG 已开启，记录 DEBUG 日志")
    if previous:
        log.warning("上次运行（%s）没有正常退出，可能是闪退或被强制结束；请查看 %s 和上一段日志",
                    previous, CRASH_LOG)
    _log_environment(root)
    return directory


def _log_environment(root: Path) -> None:
    frozen = bool(getattr(sys, "frozen", False))
    log.info("运行方式：%s；程序目录：%s", "打包版" if frozen else "源码", root)
    log.info("系统：%s；Python %s（%s）", platform.platform(), platform.python_version(),
             platform.architecture()[0])
    try:
        import PySide6
        from PySide6 import QtCore
        log.info("PySide6 %s；Qt %s", PySide6.__version__, QtCore.qVersion())
    except Exception as error:                      # 依赖缺失由自检报告，这里只记一笔
        log.error("无法读取 PySide6 版本：%r", error)
    args = [arg for arg in sys.argv[1:]]
    if args:
        log.info("启动参数：%s", " ".join(args))


def log_version(version: str | None) -> None:
    log.info("版本：%s", version or "开发版（无 update-version.txt）")


# ---------------------------------------------------------------------------- 异常兜底

def _install_hooks() -> None:
    hook_log = logging.getLogger("wt.uncaught")

    def excepthook(kind, value, traceback):
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, value, traceback)
            return
        hook_log.critical("未捕获的异常", exc_info=(kind, value, traceback))

    def thread_excepthook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        hook_log.critical("线程 %s 中未捕获的异常", name,
                          exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def unraisablehook(unraisable):
        hook_log.error("无法抛出的异常（%s）：%r", unraisable.err_msg or "unraisable",
                       unraisable.object,
                       exc_info=(unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback))

    # PySide6 槽函数里的异常走 PyErr_Print → sys.excepthook，这里一并接住，程序继续运行。
    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook
    sys.unraisablehook = unraisablehook


def install_qt_message_handler() -> None:
    """Qt 自己的 warning / critical 也进日志（qDebug 只在 WT_DEBUG 时记录）。"""
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    qt_log = logging.getLogger("qt")
    levels = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def handler(kind, context, message):
        where = ""
        if context is not None and context.file:
            where = f" ({context.file}:{context.line})"
        qt_log.log(levels.get(kind, logging.WARNING), "%s%s", message, where)

    qInstallMessageHandler(handler)


def _enable_faulthandler(directory: Path | None) -> None:
    global _crash_stream
    if directory is None:
        return
    path = directory / _crash_name
    try:
        _crash_stream = open(path, "a", encoding="utf-8")
        _crash_stream.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} 会话 {SESSION} ====\n")
        _crash_stream.flush()
        faulthandler.enable(file=_crash_stream, all_threads=True)
    except OSError as error:
        log.warning("无法启用崩溃记录 %s：%s", _crash_name, error)


def _rotate_crash_log(limit_bytes: int) -> None:
    """crash.log 超过上限时改名为 crash.log.1（覆盖旧的），再重新挂上 faulthandler。"""
    global _crash_stream
    directory = _log_dir
    if directory is None or _crash_stream is None:
        return
    path = directory / _crash_name
    try:
        if path.stat().st_size <= limit_bytes:
            return
    except OSError:
        return
    faulthandler.disable()
    _crash_stream.close()
    _crash_stream = None
    try:
        os.replace(path, path.with_name(_crash_name + ".1"))
    except OSError as error:
        log.warning("crash.log 超过上限但无法轮换：%s", error)
    _enable_faulthandler(directory)


def _remove_surplus_backups(base: Path, keep: int) -> int:
    """保留份数调小后，删掉编号超出的旧文件（RotatingFileHandler 自己不会删）。"""
    removed = 0
    for path in base.parent.glob(base.name + ".*"):
        suffix = path.name[len(base.name) + 1:]
        if suffix.isdigit() and int(suffix) > keep:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def apply_log_settings(settings) -> None:
    """按 config.LogCfg 调整日志上限与级别，可在运行中反复调用。

    settings 需有 max_file_mb、backups、crash_max_mb、debug 四个属性；
    取值应已经过 LogCfg.clamped() 校正（load_config / save_log_settings 都会做）。
    """
    max_bytes = max(1, int(float(settings.max_file_mb) * _MB))
    backups = 1 if _secondary else max(1, int(settings.backups))   # 多开的会话日志只留 1 份旧文件
    debug = bool(settings.debug) or _env_debug
    removed = 0
    for handler in _file_handlers:
        handler.maxBytes = max_bytes
        handler.backupCount = backups
        removed += _remove_surplus_backups(Path(handler.baseFilename), backups)
    level = logging.DEBUG if debug else logging.INFO
    logging.getLogger().setLevel(level)
    if _file_handlers:
        _file_handlers[0].setLevel(level)
    if _console_handler is not None:
        _console_handler.setLevel(logging.DEBUG if debug else logging.WARNING)
    _rotate_crash_log(max(1, int(float(settings.crash_max_mb) * _MB)))
    total = 2 * max_bytes * (backups + 1) + 2 * int(float(settings.crash_max_mb) * _MB)
    log.info("日志设置：单文件 %.0f MB，保留 %d 份，crash.log %.0f MB，总占用上限约 %.0f MB%s%s",
             max_bytes / _MB, backups, float(settings.crash_max_mb), total / _MB,
             "，记录 DEBUG" if debug else "",
             f"，已删除 {removed} 个超出份数的旧日志" if removed else "")


# ---------------------------------------------------------------------------- 正常退出标记

def _check_previous_run(directory: Path | None) -> str:
    """返回上次未正常退出的那次运行的描述；正常则返回空串。随后写入本次运行的标记。"""
    if directory is None:
        return ""
    mark = directory / RUNNING_MARK
    previous = ""
    try:
        if mark.is_file():
            previous = mark.read_text(encoding="utf-8", errors="replace").strip() or "未知会话"
        mark.write_text(f"会话 {SESSION}，启动于 {time.strftime('%Y-%m-%d %H:%M:%S')}", encoding="utf-8")
    except OSError:
        pass
    return previous


def mark_clean_exit(exit_code: int | None = None) -> None:
    """正常退出时调用（QApplication.aboutToQuit 和 app.exec() 返回后都可以调，只记一次）。"""
    global _exit_logged
    with _lock:
        if _exit_logged:
            return
        _exit_logged = True
    minutes = (time.monotonic() - _started_at) / 60
    suffix = f"，退出码 {exit_code}" if exit_code is not None else ""
    log.info("==== 正常退出（运行 %.1f 分钟%s）====", minutes, suffix)
    if _log_dir is None or _secondary:
        return
    try:
        (_log_dir / RUNNING_MARK).unlink()
    except OSError:
        pass


def uptime_ms() -> int:
    return int((time.monotonic() - _started_at) * 1000)


# ---------------------------------------------------------------------------- 启动自检

OK, INFO, WARN, ERROR = "通过", "提示", "警告", "错误"
_LEVELS = {OK: logging.INFO, INFO: logging.INFO, WARN: logging.WARNING, ERROR: logging.ERROR}


@dataclass(frozen=True)
class Check:
    status: str
    item: str
    detail: str


class _Checks:
    def __init__(self):
        self.items: list[Check] = []

    def add(self, status: str, item: str, detail: str = "") -> None:
        check = Check(status, item, detail)
        self.items.append(check)
        startup_log.log(_LEVELS[status], "[自检] %s | %s | %s", status, item, detail)

    @property
    def problems(self) -> list[Check]:
        return [c for c in self.items if c.status in (WARN, ERROR)]


REQUIRED_MODULES = (
    ("PySide6", "PySide6（界面）"),
    ("httpx", "httpx（8111 接口与更新）"),
    ("yaml", "PyYAML（配置文件）"),
    ("PIL", "Pillow（地图图像处理）"),
)


def check_dependencies() -> list[Check]:
    """只查找模块、不导入，几乎不耗时。应在导入主窗口之前调用，缺依赖时日志里能先看到原因。"""
    checks = _Checks()
    if sys.version_info < (3, 12):
        checks.add(WARN, "Python 版本", f"{platform.python_version()}，项目要求 3.12 及以上")
    for module, label in REQUIRED_MODULES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if found:
            checks.add(OK, "依赖", label)
        else:
            checks.add(ERROR, "依赖", f"缺少 {label}，程序无法正常启动")
    if sys.platform == "win32":
        try:
            winrt = importlib.util.find_spec("winrt.windows.system") is not None
        except (ImportError, ValueError):
            winrt = False
        if not winrt:
            checks.add(INFO, "依赖", "缺少 winrt，打开网页链接时改用系统默认方式")
    return checks.items


def _check_file(checks: _Checks, path: Path, item: str, missing_status: str, effect: str) -> bool:
    try:
        ok = path.is_file() and path.stat().st_size > 0
    except OSError:
        ok = False
    if ok:
        checks.add(OK, item, path.name)
    else:
        checks.add(missing_status, item, f"缺少或为空：{path}；{effect}")
    return ok


def _check_heatmaps(checks: _Checks, data_root: Path, resources: Path, frozen: bool) -> None:
    """热力图包：只核对 manifest 和成员大小，不逐张算 sha256（50MB，留给真正显示时校验）。"""
    try:
        from zipfile import ZipFile

        from .agent.heatmaps import HeatmapArchive, HeatmapPackStatus
        archive = HeatmapArchive(data_root, resources)
        inspection = archive.inspect("")
        selection = inspection.selection
        if selection.status is HeatmapPackStatus.MISSING:
            checks.add(INFO, "热力图", "未安装热力图包，热力图功能不可用（轻量包或源码运行属正常）")
            return
        pack = inspection.pack
        if selection.reason in ("custom-pack-unreadable", "custom-image-unreadable"):
            checks.add(WARN, "热力图",
                       f"自定义热力图包损坏或无法读取，已回退内置热力图包：{mask_path(str(pack or archive.bundled_path))}")
        assets = inspection.assets if selection.status is HeatmapPackStatus.READY else None
        if not assets or pack is None:
            checks.add(WARN, "热力图", f"热力图包无法读取或 manifest 无效：{mask_path(str(pack or archive.path))}")
            return
        with ZipFile(pack) as zf:
            sizes = {info.filename: info.file_size for info in zf.infolist()}
        broken = [a.level for a in assets.values() if sizes.get(a.member) != a.length]
        unaligned = [a.level for a in assets.values() if a.bounds is None]
        if broken:
            checks.add(WARN, "热力图", f"{len(broken)} 张图在包内缺失或大小不符：{', '.join(broken[:5])}")
        if unaligned:
            checks.add(INFO, "热力图", f"{len(unaligned)} 张图没有对齐坐标，只能在离线底图上显示")
        if not broken:
            checks.add(OK, "热力图", f"{len(assets)} 张，来自 {mask_path(str(pack))}")
    except Exception as error:
        checks.add(WARN, "热力图", f"检查失败：{type(error).__name__}: {error}")


def run_startup_checks(*, root: Path, resources: Path, config_path: Path, cfg, data_root: Path) -> list[Check]:
    """粗略检查配置、数据目录和随包资源。只记录，不修复，不阻断启动。"""
    started = time.monotonic()
    checks = _Checks()
    frozen = bool(getattr(sys, "frozen", False))

    if _log_dir is None:
        checks.add(WARN, "日志", "程序目录、用户目录和临时目录都无法写入日志，本次运行不留日志；"
                                 "出问题时诊断报告信息会不完整")

    # ---- 配置文件
    if config_path.is_file() and config_path.name != "config.yaml":
        checks.add(INFO if not frozen else WARN, "配置文件",
                   f"没有 config.yaml，正在使用默认配置 {config_path.name}（只读参考，不会被修改）")
    elif not config_path.is_file():
        if frozen:
            checks.add(WARN, "配置文件", f"找不到 {config_path}，全部使用默认值")
        else:
            checks.add(INFO, "配置文件", "没有 config.yaml，使用默认配置（源码运行时属正常，设置昵称后会自动生成）")
    if config_path.is_file():
        issues = list(getattr(cfg, "load_issues", []) or [])
        if issues:
            for issue in issues:
                checks.add(ERROR if "解析失败" in issue else WARN, "配置文件", issue)
        else:
            checks.add(OK, "配置文件", str(config_path))
        if config_path.name == "config.yaml" and not os.access(config_path, os.W_OK):
            checks.add(WARN, "配置文件", "只读，修改昵称将无法保存")
    if frozen and config_path.parent != root:
        checks.add(WARN, "配置文件", "程序目录中没有可写的 config.yaml，正在使用包内只读默认配置")
    if not getattr(cfg.identity, "my_nick", ""):
        checks.add(INFO, "昵称", "尚未设置，敌友识别不可用")
    else:
        checks.add(OK, "昵称", "已设置")
    if cfg.web.enabled:
        checks.add(INFO, "手机显示", f"配置为启动即开启，监听 {host_label(cfg.web.host)}:{cfg.web.port}")

    # ---- 8111 端口来源
    try:
        from .agent.client import detect_port
        detected = detect_port(cfg.config_blk_path, cfg.port)
        if detected != cfg.port:
            checks.add(WARN, "8111 端口",
                       f"config.yaml 填的是 {cfg.port}，但游戏 config.blk 中是 {detected}，实际使用 {detected}")
        else:
            checks.add(OK, "8111 端口", f"{host_label(cfg.host)}:{detected}")
    except Exception as error:
        checks.add(WARN, "8111 端口", f"端口探测失败：{error!r}")

    # ---- 数据目录
    if _writable_dir(data_root):
        checks.add(OK, "数据目录", f"可写：{data_root}")
    else:
        checks.add(ERROR, "数据目录",
                   f"不可写：{data_root}；地图缓存、标点方案和界面偏好都无法保存。请把程序放到有写权限的文件夹")
    try:
        free = shutil.disk_usage(data_root if data_root.exists() else root).free
        if free < _LOW_DISK_ERROR:
            checks.add(ERROR, "磁盘空间", f"仅剩 {free / 1024 ** 2:.0f} MB")
        elif free < _LOW_DISK_WARN:
            checks.add(WARN, "磁盘空间", f"仅剩 {free / 1024 ** 2:.0f} MB")
        else:
            checks.add(OK, "磁盘空间", f"剩余 {free / 1024 ** 3:.1f} GB")
    except OSError as error:
        checks.add(WARN, "磁盘空间", f"无法读取：{error}")
    maps_dir = data_root / "maps"
    try:
        count = sum(1 for p in maps_dir.glob("*/base.png")) if maps_dir.is_dir() else 0
        checks.add(OK if count else INFO, "地图库", f"{count} 张已缓存底图")
    except OSError as error:
        checks.add(WARN, "地图库", f"无法读取：{error}")

    # ---- 随包资源
    _check_file(checks, resources / "assets" / "app.ico", "资源", INFO, "窗口不显示图标")
    _check_file(checks, resources / "assets" / "fonts" / "rajdhani" / "Rajdhani-Bold.ttf", "资源", WARN,
                "地图网格数字改用系统字体")
    static = resources / "src" / "web" / "static"
    for name in ("index.html", "app.js", "style.css"):
        _check_file(checks, static / name, "资源", WARN, "手机显示无法使用")
    if frozen:
        _check_file(checks, resources / "update-version.txt", "资源", WARN, "无法识别当前版本，自动更新不可用")
        if not (root / "licenses").is_dir():
            checks.add(WARN, "资源", "缺少 licenses 文件夹，请完整解压 ZIP")

    _check_heatmaps(checks, data_root, resources, frozen)

    # ---- 上次更新遗留
    update_error = root / ".wt-update-error.txt"
    if update_error.is_file():
        try:
            text = update_error.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            text = ""
        checks.add(WARN, "自动更新", f"上次更新失败：{text[:500] or '（无详情）'}")
    # 正在完成的这次更新（WT_UPDATE_READY 所在目录）和已完成待清理的（有 done）不算遗留
    ready = os.environ.get("WT_UPDATE_READY")
    current = Path(ready).parent if ready else None
    leftovers = [p.name for pattern in (".wt-update-*", "wt-update-*") for p in root.glob(pattern)
                 if p.is_dir() and p != current and not (p / "done").is_file()]
    if leftovers:
        checks.add(INFO, "自动更新", f"有 {len(leftovers)} 个未清理的更新临时目录：{', '.join(leftovers[:3])}")

    problems = checks.problems
    errors = sum(1 for c in problems if c.status == ERROR)
    summary = (f"[自检] 汇总 | 共 {len(checks.items)} 项，{errors} 个错误，{len(problems) - errors} 个警告，"
               f"耗时 {int((time.monotonic() - started) * 1000)} ms")
    startup_log.log(logging.ERROR if errors else logging.WARNING if problems else logging.INFO, summary)
    global _last_checks
    _last_checks = list(checks.items)
    return checks.items


# ---------------------------------------------------------------- 诊断报告（给用户复制发送）
_REPORT_ERROR_LINES = 20
_LIVE_MAP_OUTCOMES = frozenset(("未请求", "空响应", "解析为空", "异常", "跨图复核丢弃", "已送出"))
_LIVE_MAP_REASONS = frozenset(("未连接", "地图无效", "底图未就绪", "底图接口异常"))
_LIVE_MAP_MODES = {"follow": "跟随载具", "ground": "固定陆战地图", "air": "固定空战地图", "adaptive": "空地自适应"}
_MISSING = object()


def _live_attr(obj, name: str, default=_MISSING):
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _live_flag(value, true: str, false: str) -> str:
    if value is None or value is _MISSING:
        return "未知"
    try:
        return true if bool(value) else false
    except Exception:
        return "未知"


def _classify_live_map_object(obj) -> str:
    """按 MapObj 的实际模型属性归类，只返回白名单类别名。"""
    obj_type = _live_attr(obj, "type", "")
    icon = _live_attr(obj, "icon", "")
    obj_type = obj_type if isinstance(obj_type, str) else ""
    icon = icon if isinstance(icon, str) else ""
    if obj_type == "capture_zone" or icon == "capture_zone":
        return "zone"
    if obj_type.startswith("respawn_base") or icon.startswith("respawn_base"):
        return "spawn"
    is_player = False
    try:
        is_player = bool(_live_attr(obj, "is_player", False))
    except Exception:
        pass
    if is_player:
        return "player"
    is_segment = bool(_live_attr(obj, "is_segment", False))
    if is_segment:
        return "other"
    words = tuple(value.strip().lower() for value in (obj_type, icon))
    if any(value in ("bombing_point", "defending_point", "pillbox")
           or value.replace("_", "").replace("-", "") in ("lightpillbox", "heavypillbox")
           for value in words):
        return "other"
    if any(value == "point_of_interest" for value in words):
        return "other"
    side = _live_attr(obj, "side", "")
    if isinstance(side, str) and side == "friend":
        return "friend"
    return "other"


def _format_live_map(window) -> list[str]:
    """[实时地图] 段：独立容错，只输出白名单状态和统计，不输出任何原文/坐标/异常。"""
    lines = ["[实时地图]"]
    if window is None:
        lines.append("- 界面对象：未提供")
        return lines

    poller = _live_attr(window, "poller", None)
    snap = _live_attr(poller, "map_objects_snapshot", None) if poller is not None else None
    if snap is None or snap is _MISSING:
        lines.append("- 对象快照：不可用")
    else:
        age_text = "未知"
        try:
            at = _live_attr(snap, "at", None)
            if isinstance(at, (int, float)) and not isinstance(at, bool):
                age = time.monotonic() - float(at)
                if math.isfinite(age):
                    age_text = f"{max(0.0, age):.1f} 秒"
        except Exception:
            pass
        ready = _live_flag(_live_attr(snap, "map_ready", None), "是", "否")
        requested = _live_flag(_live_attr(snap, "requested", None), "是", "否")
        outcome = _live_attr(snap, "outcome", "")
        outcome_text = outcome if isinstance(outcome, str) and outcome in _LIVE_MAP_OUTCOMES else "未知"
        reason = _live_attr(snap, "not_requested_reason", "")
        if isinstance(reason, str) and reason in _LIVE_MAP_REASONS:
            reason_text = reason
            if reason == "底图未就绪":
                size = _live_attr(snap, "base_rejected_size", None)
                if (isinstance(size, (tuple, list)) and len(size) == 2
                        and all(isinstance(v, int) and not isinstance(v, bool)
                                and 0 < v <= 100_000 for v in size)):
                    reason_text += f"（{size[0]}x{size[1]} 被拒绝）"
        else:
            reason_text = "无" if reason in ("", None) else "未知"
        counts = []
        for label, field in (("原始", "raw_count"), ("解析", "parsed_count"), ("送出", "sent_count")):
            value = _live_attr(snap, field, None)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10**9:
                counts.append(f"{label} {value}")
            else:
                counts.append(f"{label} 未知")
        lines.append(
            f"- 对象快照：距今 {age_text}；已请求 {requested}；底图就绪 {ready}；"
            f"结果 {outcome_text}；未请求原因 {reason_text}；" + "，".join(counts))

    online = _live_flag(_live_attr(window, "_online", None), "在线", "离线")
    locked = _live_flag(_live_attr(window, "_map_locked", None), "是", "否")
    prefs = _live_attr(window, "ui_prefs", None)
    mode = _live_attr(prefs, "desktop_map_mode", None) if prefs is not None else None
    mode_text = _LIVE_MAP_MODES.get(mode, "未知") if isinstance(mode, str) else "未知"
    lines.append(f"- 界面：连接 {online}；离线锁定 {locked}；桌面模式 {mode_text}")

    view = _live_attr(window, "map_view", None)
    count_text = "未知"
    stale_text = "未知"
    if view is not None and view is not _MISSING:
        try:
            last = view.last_objects()
            if isinstance(last, (list, tuple)):
                count_text = str(len(last))
        except Exception:
            pass
        if locked == "是":
            stale_text = "离线规划"
        elif count_text == "0":
            stale_text = "空视图"
        elif online != "在线":
            stale_text = "离线"
        else:
            stale_text = _live_flag(_live_attr(view, "_objs_stale", _MISSING), "过期", "实时")
    lines.append(f"- 地图视图：视图保留 {count_text} 个；过期状态 {stale_text}")

    objs = _live_attr(window, "_game_objects", None)
    if not isinstance(objs, (list, tuple)):
        lines.append("- 界面收到：不可用")
    else:
        counts = {"total": len(objs), "player": 0, "friend": 0, "zone": 0, "spawn": 0, "other": 0}
        for obj in objs:
            try:
                kind = _classify_live_map_object(obj)
            except Exception:
                kind = "other"
            counts[kind] = counts.get(kind, 0) + 1
        lines.append(
            f"- 界面收到：共 {counts['total']} 个；本人 {counts['player']}，"
            f"友军 {counts['friend']}，占领区 {counts['zone']}，出生点 {counts['spawn']}，"
            f"其他 {counts['other']}")
    return lines


def _recent_problem_lines(limit: int = _REPORT_ERROR_LINES) -> list[str]:
    """本会话错误日志里最近的警告/错误标题行（不含调用栈，调用栈让用户发 logs 文件夹）。"""
    if len(_file_handlers) < 2:
        return []
    path = Path(_file_handlers[1].baseFilename)
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 256 * 1024))
            text = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    marker = f"| {SESSION} |"
    lines = [line for line in text.splitlines() if marker in line]
    return lines[-limit:]


def report(root: Path, version: str | None, window=None) -> str:
    """生成可直接复制发送的诊断报告。

    只取版本与系统、启动自检的问题项、本会话最近的警告/错误标题、上次更新失败说明，
    以及可选的 [实时地图] 白名单状态快照；每一段都经过 scrub()
    （用户目录显示为 ~，局域网地址隐去）。
    """
    from datetime import datetime

    lines = [
        f"{APP_NAME} 诊断报告",
        f"生成时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %z')}",
        f"版本：{version or 'source'}；会话：{SESSION}",
        f"系统：{platform.platform()}；Python {platform.python_version()}",
        f"日志目录：{scrub(str(_log_dir)) if _log_dir else '（无，日志无法写入）'}",
    ]
    if _previous_run_note:
        lines.append(f"上次运行：{_previous_run_note}")

    problems = [c for c in _last_checks if c.status in (WARN, ERROR)]
    lines.append("")
    lines.append(f"[启动自检] 共 {len(_last_checks)} 项，{len(problems)} 个问题")
    lines += [f"- {c.status} | {c.item} | {scrub(c.detail)}" for c in problems]

    recent = _recent_problem_lines()
    lines.append("")
    lines.append(f"[本次运行最近的警告和错误] {len(recent)} 条")
    lines += [scrub(line) for line in recent] or ["（无）"]

    for name in (".wt-update-error.txt", ".wt-update-error.previous.txt"):
        path = root / name
        try:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace").strip()[:500]
                lines += ["", f"[{'上次更新失败' if name == '.wt-update-error.txt' else '更早一次更新失败'}]",
                          scrub(text)]
        except OSError:
            pass
    lines.append("")
    try:
        lines += [scrub(line) for line in _format_live_map(window)]
    except Exception:
        lines += ["[实时地图]", "- 格式化失败"]
    lines += ["", "需要更多细节时，请把程序目录下的 logs 文件夹一起发来。"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------- 运行中检查

runtime_log = logging.getLogger("wt.runtime")

RUNTIME_CHECK_SECONDS = 300          # 粗检查间隔
_SUMMARY_SECONDS = 3600              # 状态摘要间隔
_POLLER_STALL_SECONDS = 60           # 轮询循环多久没推进算卡住
_MEMORY_WARN_MB = 1024               # 超过后告警，此后每再涨 25% 再告警一次
_SLOW_CHECK_SECONDS = 1.0


def process_memory_mb() -> tuple[float | None, str]:
    """返回 (当前进程内存 MB, 口径说明)。拿不到返回 (None, "")。不依赖 psutil。"""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
            kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            if kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                # 私有提交量比工作集更能反映泄漏（工作集会被系统换出而变小）
                return counters.PagefileUsage / _MB, "私有内存"
            return None, ""
        statm = Path("/proc/self/statm")
        if statm.is_file():
            pages = int(statm.read_text().split()[1])
            return pages * os.sysconf("SC_PAGE_SIZE") / _MB, "常驻内存"
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak / (_MB if sys.platform == "darwin" else 1024), "峰值内存"
    except Exception:
        return None, ""


class RuntimeMonitor:
    """运行中的粗检查。状态变化时才写日志（出问题一条、恢复一条），不刷屏。

    poller 需提供 isRunning()、_stop（threading.Event）和 heartbeat（time.monotonic 值）。
    """

    def __init__(self, *, data_root: Path, poller=None):
        self.data_root = data_root
        self.poller = poller
        self._status: dict[str, str] = {}
        self._memory_alarm_mb = float(_MEMORY_WARN_MB)
        self._sample_start = time.monotonic()
        self._cpu_start = time.process_time()
        self._sampled_max_mb = None
        self._next_summary = self._sample_start + _SUMMARY_SECONDS
        self._write_failures_seen = 0
        self.checks = 0

    def _report(self, item: str, status: str, detail: str) -> None:
        previous = self._status.get(item, OK)
        self._status[item] = status
        if status == previous:
            return
        if status == OK:
            runtime_log.info("[运行] 已恢复 | %s | %s", item, detail)
            return
        level = logging.ERROR if status == ERROR else logging.WARNING
        runtime_log.log(level, "[运行] %s | %s | %s", status, item, detail)

    def check(self) -> None:
        started = time.monotonic()
        self.checks += 1
        try:
            self._check_disk()
            self._check_log_dir()
            memory = self._check_memory()
            self._check_poller()
            if started >= self._next_summary:
                self._next_summary = started + _SUMMARY_SECONDS
                self._summary(memory)
        except Exception:
            runtime_log.exception("[运行] 检查本身出错")
        spent = time.monotonic() - started
        if spent > _SLOW_CHECK_SECONDS:
            runtime_log.warning("[运行] 检查耗时 %.1f 秒，界面可能短暂卡顿（磁盘响应慢？）", spent)

    def _check_disk(self) -> None:
        seen = set()
        for item, path in (("磁盘空间", self.data_root), ("日志磁盘空间", _log_dir)):
            if path is None:
                continue
            try:
                target = path if path.exists() else path.parent
                device = target.stat().st_dev
                if device in seen:
                    continue
                seen.add(device)
                free = shutil.disk_usage(target).free
            except OSError as error:
                self._report(item, WARN, f"无法读取：{error}")
                continue
            if free < _LOW_DISK_ERROR:
                self._report(item, ERROR, f"仅剩 {free / _MB:.0f} MB，地图缓存和日志可能写入失败")
            elif free < _LOW_DISK_WARN:
                self._report(item, WARN, f"仅剩 {free / _MB:.0f} MB")
            else:
                self._report(item, OK, f"剩余 {free / 1024 ** 3:.1f} GB")

    def _check_log_dir(self) -> None:
        if _log_dir is None:
            return
        failures = _write_failures
        if not _writable_dir(_log_dir):
            self._report("日志目录", ERROR, f"已不可写：{_log_dir}")
        elif failures > self._write_failures_seen:
            self._report("日志目录", WARN, f"有 {failures - self._write_failures_seen} 条日志写入失败（文件被占用或磁盘出错）")
        else:
            self._report("日志目录", OK, "可写")
        self._write_failures_seen = failures

    def _check_memory(self) -> tuple[float | None, str]:
        memory, kind = process_memory_mb()
        if memory is None:
            return memory, kind
        self._sampled_max_mb = max(self._sampled_max_mb or 0, memory)
        if memory >= self._memory_alarm_mb:
            runtime_log.warning("[运行] 警告 | 内存 | %s %.0f MB（运行 %.0f 分钟），可能有泄漏", kind, memory,
                                (time.monotonic() - _started_at) / 60)
            self._memory_alarm_mb = memory * 1.25
        return memory, kind

    def _check_poller(self) -> None:
        # 可以传轮询线程本身，也可以传"取当前轮询线程"的函数：刷新重连会换成新线程。
        poller = self.poller() if callable(self.poller) else self.poller
        if poller is None:
            return
        stopping = getattr(getattr(poller, "_stop", None), "is_set", lambda: False)()
        if stopping:
            return
        if not poller.isRunning():
            self._report("轮询线程", ERROR, "已停止，地图和状态不再更新；请查看上方的崩溃记录并重启程序")
            return
        beat = getattr(poller, "heartbeat", None)
        idle = time.monotonic() - beat if beat is not None else 0.0
        if idle > _POLLER_STALL_SECONDS:
            self._report("轮询线程", WARN, f"已 {idle:.0f} 秒没有推进，可能卡在地图处理或网络请求")
        else:
            self._report("轮询线程", OK, "正常")

    def _summary(self, memory: tuple[float | None, str]) -> None:
        value, kind = memory
        now, cpu = time.monotonic(), time.process_time()
        # 与任务管理器的整机口径相同，进程 CPU 时间包含所有线程。
        elapsed = now - self._sample_start
        usage = 100 * (cpu - self._cpu_start) / elapsed / (os.cpu_count() or 1) if elapsed > 0 else 0
        detail = f"{kind} {value:.0f} MB" if value is not None else "内存未知"
        if self._sampled_max_mb is not None:
            detail += f"（本时段采样最高 {self._sampled_max_mb:.0f} MB）"
        self._sample_start, self._cpu_start = now, cpu
        self._sampled_max_mb = None
        problems = [f"{item}={status}" for item, status in self._status.items() if status != OK]
        runtime_log.info("[运行] 状态 | 已运行 %.1f 小时 | %s | 进程平均 CPU %.2f%% | 线程 %d | %s",
                         (now - _started_at) / 3600, detail, usage,
                         threading.active_count(), "问题：" + "，".join(problems) if problems else "无异常")


def start_runtime_monitor(parent, *, data_root: Path, poller=None,
                          interval_s: float = RUNTIME_CHECK_SECONDS) -> RuntimeMonitor:
    """在界面线程启动定时粗检查。parent 为 QObject（通常是 QApplication），定时器随它销毁。"""
    from PySide6.QtCore import QTimer

    monitor = RuntimeMonitor(data_root=data_root, poller=poller)
    timer = QTimer(parent)
    timer.setInterval(int(interval_s * 1000))
    timer.timeout.connect(monitor.check)
    timer.start()
    monitor.timer = timer
    runtime_log.info("[运行] 运行中检查已开启，每 %.0f 分钟一次", interval_s / 60)
    return monitor
