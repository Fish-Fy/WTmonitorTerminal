"""完成软件更新：由**新版本程序自己**（work/stage 里的 exe，带 --finish-update）执行替换。

为什么不用 PowerShell 脚本：未签名程序在后台以隐藏窗口启动 `powershell -EncodedCommand`，
再由脚本挪走主程序、放入新 exe 并启动，正是"木马自我替换"的行为特征，卡巴斯基会按
PDM:Trojan.Win32.Generic 拦截。这里改成常规更新器的做法：旧版启动新版程序（可见窗口），
新版等旧版退出后把旧文件挪到备份、把自己所在的 stage 复制进程序目录，再启动正式位置的新版。

安装流程：
  1. 校验工作目录（在程序目录下、名字合规、不是重解析点），拿 .wt-update.lock；
  2. 检查同目录其他实例，通过后写 accepted 通知旧版关闭，最多等 45 秒；
  3. 同目录还有别的终端在运行就放弃（旧版不重启，避免多开）；
  4. 旧文件 → work/previous，新文件从 stage 复制到程序目录（exe 最后放）；
  5. 启动新版并等它写 ready（最多 60 秒），成功后写 done，由新版清理工作目录；
  6. 任一步失败：结束新进程、按相反顺序回滚、写 .wt-update-error.txt、重启旧版；
     回滚成功同样写 done 交给下次启动清理，回滚失败才保留工作目录（里面是旧版本备份）。
日志写到 logs/update.log，与主日志同样经过 diagnostics.scrub()（用户目录显示为 ~、隐去局域网地址）。
进度窗口在写 accepted **之前**创建：Qt 平台插件初始化失败会直接终止进程（不是 Python 异常，接不住），
这时旧版还开着，会提示"更新器未能启动"，程序文件没动。窗口创建时抛出的 Python 异常则改为无窗口安装。
写 accepted 之后只剩安装线程和已经建好的窗口；窗口事件循环出错时等安装线程跑完，回滚逻辑不变。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time

FINISH_FLAG = "--finish-update"
# 同目录还有别的终端在运行：安装器在写 accepted 前退出，旧窗口保持不动，提示用户关闭后重试。
EXIT_OTHER_INSTANCES = 3
WORK_PATTERN = re.compile(r"wt-update-[a-z0-9_]+")
LOCK_FILE = ".wt-update.lock"
STATUS_FILE = ".wt-update-error.txt"
UPDATE_LOG = "update.log"
_REPARSE_POINT = 0x400
_PARENT_TIMEOUT = 45.0
_READY_TIMEOUT = 60.0

log = logging.getLogger("wt.update")


class InstallFailure(Exception):
    pass


class OtherInstanceRunning(InstallFailure):
    """同一程序目录还有别的终端在运行，本次安装不写 accepted。"""


# ---------------------------------------------------------------- 小工具
def _is_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT) or path.is_symlink()


def _retry(action, what: str, attempts: int = 10, delay: float = 0.2) -> None:
    """杀软扫描/索引服务可能短暂占用文件：重试几次再报错。"""
    for attempt in range(attempts):
        try:
            action()
            return
        except OSError as error:
            if attempt == attempts - 1:
                raise InstallFailure(f"{what}失败：{type(error).__name__} {getattr(error, 'winerror', '') or ''}"
                                     .rstrip()) from error
            time.sleep(delay)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _copy(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copy2(source, target)


class _Parent:
    """等待旧版进程退出。Windows 用只带 SYNCHRONIZE 权限的进程句柄。"""

    def __init__(self, pid: int):
        self.pid = pid
        self._handle = None
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
            if not handle:
                raise InstallFailure("找不到旧版本进程。")
            self._kernel32, self._handle = kernel32, handle
        else:
            try:
                os.kill(pid, 0)
            except OSError as error:
                raise InstallFailure("找不到旧版本进程。") from error

    def wait(self, timeout: float) -> bool:
        if self._handle is not None:
            import ctypes
            self._kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            result = self._kernel32.WaitForSingleObject(self._handle, int(timeout * 1000))
            return result == 0                                            # WAIT_OBJECT_0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(self.pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False

    def close(self) -> None:
        if self._handle is not None:
            self._kernel32.CloseHandle.argtypes = (__import__("ctypes").c_void_p,)
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def _lock_exclusive(path: Path):
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise
    return handle


def _setup_log(root: Path) -> None:
    from . import diagnostics

    handler = None
    for directory in diagnostics._log_dir_candidates(root):
        if not diagnostics._writable_dir(directory):
            continue
        path = directory / UPDATE_LOG
        try:
            if path.is_file() and path.stat().st_size > 512 * 1024:
                path.replace(path.with_name(UPDATE_LOG + ".1"))
            handler = logging.FileHandler(path, encoding="utf-8")
            break
        except OSError:
            continue
    if handler is None:
        return
    handler.setFormatter(diagnostics.MaskingFormatter("%(asctime)s | %(levelname)-7s | %(message)s",
                                                      "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# ---------------------------------------------------------------- 安装
class Installer:
    def __init__(self, work: Path, parent_pid: int, *, executable: Path | None = None):
        from .updater import EXE, UNITS

        self.exe_name, self.units = EXE, UNITS
        if _is_reparse(work) or not work.is_dir():
            raise InstallFailure("更新工作目录无效。")
        work = work.resolve()
        if not WORK_PATTERN.fullmatch(work.name):
            raise InstallFailure("更新工作目录无效。")
        self.work = work
        self.root = work.parent
        self.stage = work / "stage"
        self.backup = work / "previous"
        self.status = self.root / STATUS_FILE
        if executable is not None and executable.resolve() != (self.stage / EXE).resolve():
            raise InstallFailure("只能由下载好的新版本程序完成更新。")
        self.parent_pid = parent_pid
        self.parent: _Parent | None = None
        self.lock = None
        self.parent_closed = False
        self.moved: list[str] = []
        self.installed: list[str] = []
        self.child = None
        self.problem = ""

    # 进度窗口就绪后在主线程交接，拒绝安装时保留原窗口。
    def begin(self) -> None:
        try:
            self.lock = _lock_exclusive(self.root / LOCK_FILE)
        except OSError as error:
            raise InstallFailure("另一个更新正在进行。") from error
        try:
            self.parent = _Parent(self.parent_pid)
            # 父进程还在运行，它的登记必须跳过；同目录其他实例存在时不能写 accepted，
            # 否则旧窗口会关闭，安装失败后用户看到的是"更新器未启动"。
            from . import diagnostics
            if diagnostics.instance_running(self.root, exclude_pid=self.parent_pid):
                raise OtherInstanceRunning("同一文件夹里还有其他终端在运行，请先关闭它们再重试更新。")
            try:
                self.status.unlink(missing_ok=True)
            except OSError:
                pass
            (self.work / "accepted").write_text("", encoding="ascii")
        except BaseException:
            self.close()                              # 未接手安装：释放锁和父进程句柄
            raise
        log.info("开始安装更新：等待旧版本退出（pid %d）", self.parent_pid)

    def finish(self) -> bool:
        try:
            self._install()
            log.info("更新安装完成，新版本已启动")
            return True
        except Exception as error:                     # noqa: BLE001 - 任何失败都要回滚
            self.problem = str(error) or type(error).__name__
            log.error("更新安装失败：%s", self.problem, exc_info=not isinstance(error, InstallFailure))
            self._rollback()
            return False
        finally:
            self.close()

    def _install(self) -> None:
        from . import diagnostics

        assert self.parent is not None
        if not self.parent.wait(_PARENT_TIMEOUT):
            raise InstallFailure("旧版本没有在 45 秒内关闭。")
        self.parent_closed = True
        log.info("旧版本已退出")
        # 进程刚退出时 Windows 释放它的文件锁可能稍有延迟：给 3 秒，仍有登记被锁着才算还有终端在运行。
        deadline = time.monotonic() + 3.0
        while diagnostics.instance_running(self.root):
            if time.monotonic() > deadline:
                self.parent_closed = False             # 保留那个实例，不再多开一个
                raise InstallFailure("同一文件夹里还有其他终端在运行，请全部关闭后重试更新。")
            time.sleep(0.2)
        for unit in self.units:
            if _is_reparse(self.root / unit):
                raise InstallFailure("程序文件路径是链接或挂载点，无法安全更新。")
            if not (self.stage / unit).exists():
                raise InstallFailure("更新包不完整。")

        self.backup.mkdir(exist_ok=True)
        for unit in self.units:
            old = self.root / unit
            if old.exists():
                _retry(lambda: os.replace(old, self.backup / unit), f"备份 {unit} ")
                self.moved.append(unit)
        log.info("旧版本文件已移到备份：%s", ", ".join(self.moved))
        # exe 最后放：其余文件就位前，程序目录里没有可启动的入口。
        for unit in (*self.units[1:], self.units[0]):
            self.installed.append(unit)
            # 重试前先清掉上次没复制完的部分
            _retry(lambda: (_remove(self.root / unit), _copy(self.stage / unit, self.root / unit)),
                   f"复制 {unit} ", attempts=3, delay=0.5)
        log.info("新版本文件已复制到程序目录")

        ready = self.work / "ready"
        self.child = self._start(ready)
        deadline = time.monotonic() + _READY_TIMEOUT
        while not ready.exists():
            if self.child.poll() is not None:
                raise InstallFailure(f"新版本在打开窗口前退出了（退出码 {self.child.returncode}）。")
            if time.monotonic() > deadline:
                raise InstallFailure("新版本 60 秒内没有完成启动。")
            time.sleep(0.15)
        self._write_done()                            # 标记失败只记警告，不回滚已成功的安装

    def _start(self, ready: Path | None = None):
        from .external_process import start_system_program

        # WT_UPDATE_LAUNCH：本更新锁还没释放，告诉新进程这是安装程序启动的，不必等更新结束
        environment = {"WT_UPDATE_LAUNCH": "1"}
        if ready:
            environment["WT_UPDATE_READY"] = str(ready)
        return start_system_program([str(self.root / self.exe_name)], cwd=self.root,
                                    environment=environment, hidden=False,
                                    remove=("WT_UPDATE_WORK", "WT_UPDATE_PARENT", "WT_UPDATE_READY",
                                            "WT_UPDATE_LANG"))

    def _rollback(self) -> None:
        try:
            if self.child is not None and self.child.poll() is None:
                self.child.kill()
                self.child.wait(5)
            for unit in reversed(self.installed):
                _retry(lambda: _remove(self.root / unit), f"撤回 {unit} ")
            for unit in reversed(self.moved):
                _retry(lambda: os.replace(self.backup / unit, self.root / unit), f"恢复 {unit} ")
        except Exception as error:                     # noqa: BLE001
            from .diagnostics import scrub
            backup = self.backup.relative_to(self.root)
            log.error("回滚失败：%s；旧版本文件在程序目录的 %s", error, backup)
            self._write_status(scrub(f"{self.problem}\r\nRecovery: {backup}\r\n{error}"))
            return                                     # 真正回滚失败：保留备份，不写 done
        if self.moved or self.installed:
            log.info("已回滚到旧版本")
        self._write_status(self.problem)
        # 已完整恢复：临时目录里没有需要保留的东西，交给下次启动清理（本进程还在 stage 里运行）。
        # 写标记失败只记警告，不能阻止下面的旧版本重启。
        self._write_done()
        if self.parent_closed:
            try:
                self._start()
                log.info("已重新启动旧版本")
            except Exception as error:                 # noqa: BLE001 - 文件已恢复，启动失败不再回滚
                log.error("旧版本已恢复，但无法重新启动：%s", error)

    def _write_done(self) -> None:
        """写清理标记；失败只记警告，不影响安装成功或回滚后的重启。"""
        try:
            (self.work / "done").write_text("", encoding="ascii")
        except OSError as error:
            log.warning("无法写入更新清理标记：%s", error)

    def _write_status(self, text: str) -> None:
        from .diagnostics import scrub
        try:
            self.status.write_text(scrub(text), encoding="utf-8")
        except OSError:
            log.error("无法写入更新失败说明")

    def close(self) -> None:
        if self.parent is not None:
            self.parent.close()
        if self.lock is not None:
            self.lock.close()
            self.lock = None
            try:
                (self.root / LOCK_FILE).unlink()
            except OSError:
                pass                                   # 另一个更新正拿着它，或已删除


# ---------------------------------------------------------------- 入口
def _open_progress_window():
    """建好并显示进度窗口，返回 (app, window)；没有 Qt 或建窗口抛异常时返回 None（无窗口安装）。

    必须在 Installer.begin()（写 accepted）之前调用，理由见模块说明。
    """
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QVBoxLayout, QWidget
        from .i18n import set_language, tr

        set_language(os.environ.get("WT_UPDATE_LANG", ""))
        app = QApplication.instance() or QApplication([sys.argv[0]])
        window = QWidget(None, Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint
                         | Qt.WindowType.WindowTitleHint)
        window.setWindowTitle(tr("软件更新"))
        layout = QVBoxLayout(window)
        layout.addWidget(QLabel(tr("正在安装更新，完成后会自动打开新版本…")))
        bar = QProgressBar()
        bar.setRange(0, 0)
        layout.addWidget(bar)
        window.resize(360, 90)
        window.show()
        app.processEvents()
        return app, window
    except Exception as error:                         # noqa: BLE001 - 还没写 accepted，无窗口安装同样安全
        log.warning("更新进度窗口无法显示（%s），改为无窗口安装", type(error).__name__)
        return None


def _show_progress(installer: Installer, ui=None) -> bool:
    """在已建好的进度窗口里跑安装线程，复制完成后自动关闭；ui 为 None 时无窗口安装。"""
    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(installer.finish()), name="update-install")
    worker.start()
    if ui is not None:
        try:
            from PySide6.QtCore import QTimer

            app, _window = ui
            timer = QTimer()
            timer.timeout.connect(lambda: None if worker.is_alive() else app.quit())
            timer.start(100)
            app.exec()
        except Exception as error:                     # noqa: BLE001 - 安装线程已在跑，等它结束
            log.warning("更新进度窗口出错（%s），等待安装完成", type(error).__name__)
    worker.join()
    return bool(result and result[0])


def run() -> int:
    work = os.environ.get("WT_UPDATE_WORK", "")
    try:
        parent_pid = int(os.environ.get("WT_UPDATE_PARENT", ""))
    except ValueError:
        return 1
    if not work:
        return 1
    work_path = Path(work)
    if WORK_PATTERN.fullmatch(work_path.name):
        _setup_log(work_path.parent)
    try:
        executable = Path(sys.executable) if getattr(sys, "frozen", False) else None
        installer = Installer(work_path, parent_pid, executable=executable)
    except (InstallFailure, OSError) as error:
        log.error("无法开始安装更新：%s", error)
        return 1
    ui = _open_progress_window()                      # 先建窗口，再写 accepted
    try:
        installer.begin()
    except OtherInstanceRunning as error:
        log.warning("%s", error)
        return EXIT_OTHER_INSTANCES
    except (InstallFailure, OSError) as error:
        log.error("无法开始安装更新：%s", error)
        return 1
    return 0 if _show_progress(installer, ui) else 1
