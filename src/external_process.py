"""Start a Windows system program outside the bundled Python DLL environment."""
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from threading import Lock


_launch_lock = Lock()


@contextmanager
def system_dll_directory():
    if not getattr(sys, "frozen", False):
        yield
        return

    import ctypes

    # SetDllDirectory is process-wide and inherited when Windows creates a child.
    with _launch_lock:
        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        if not set_directory(None):
            raise ctypes.WinError()
        try:
            yield
        finally:
            if not set_directory(sys._MEIPASS):
                raise ctypes.WinError()


def start_system_program(command, *, cwd, environment=None, hidden=True, remove=()):
    """hidden=False 用于启动本程序的 GUI 版本（更新时），不加 CREATE_NO_WINDOW。"""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("_PYI_") and key not in remove}
    if environment:
        env.update(environment)
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # 子进程是另一个独立的打包程序
    flags = subprocess.CREATE_NO_WINDOW if hidden and os.name == "nt" else 0
    options = dict(cwd=cwd, env=env, creationflags=flags,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if getattr(sys, "frozen", False):
        bundle = Path(sys._MEIPASS).resolve()
        env["PATH"] = os.pathsep.join(
            entry for entry in env.get("PATH", "").split(os.pathsep)
            if entry and not Path(entry.strip('"')).resolve().is_relative_to(bundle))
    with system_dll_directory():
        return subprocess.Popen(command, **options)
