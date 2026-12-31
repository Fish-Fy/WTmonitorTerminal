"""Windows 手机显示入站放行：只对系统自带的 netsh.exe 申请管理员权限，不提升主程序。

热点修复与普通局域网放行使用独立规则，均由用户手动触发，不自动执行。
为什么不用 PowerShell：原来是"隐藏窗口的 PowerShell → 再以管理员身份启动隐藏窗口的
-EncodedCommand PowerShell → 静默添加入站放行规则"，和木马改防火墙的行为几乎一样，
杀毒软件的行为检测会拦（自动更新已因同类做法被卡巴斯基报 PDM:Trojan）。
现在是安装程序普遍采用的做法：直接对 %SystemRoot%\\System32\\netsh.exe 申请管理员权限
（UAC 弹窗显示的是 Windows 自带程序），参数是明文、只来自经过校验的端口整数。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import sys

log = logging.getLogger(__name__)

HOTSPOT_SUBNET = "192.168.137.0/24"
ERROR_CANCELLED = 1223          # 用户在 UAC 弹窗点了"否"


def _check_port(port: int) -> int:
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("手机显示端口必须在 1024–65535 之间")
    return port


def rule_name(port: int) -> str:
    # 与旧版 PowerShell 建的规则显示名相同：旧规则会被直接更新，不会重复添加。
    return f"WT Phone Hotspot TCP {_check_port(port)}"


def lan_rule_name(port: int) -> str:
    return f"WT Phone LAN TCP {_check_port(port)}"


def netsh_path() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "netsh.exe"


def lan_program() -> str:
    """当前程序（含源码运行时的 Python）的绝对路径。"""
    return os.path.abspath(sys.executable)


def repair_command(port: int, *, exists: bool = False) -> tuple[str, list[str]]:
    """返回 (netsh 路径, 参数)。规则已存在就更新为正确设置，否则新建。"""
    name = rule_name(port)
    settings = ["dir=in", "action=allow", "enable=yes", "profile=any", "protocol=TCP",
                f"localport={port}", f"remoteip={HOTSPOT_SUBNET}"]
    if exists:
        return str(netsh_path()), ["advfirewall", "firewall", "set", "rule", f"name={name}", "new", *settings]
    return str(netsh_path()), ["advfirewall", "firewall", "add", "rule", f"name={name}", *settings]


def lan_rule_command(port: int, *, exists: bool = False) -> tuple[str, list[str]]:
    """返回 (netsh 路径, 参数)：仅放行专用网络本地子网到当前程序 TCP 端口。"""
    name = lan_rule_name(port)
    settings = ["dir=in", "action=allow", "enable=yes", "profile=private", "protocol=TCP",
                f"localport={port}", "remoteip=LocalSubnet", f"program={lan_program()}"]
    if exists:
        return str(netsh_path()), ["advfirewall", "firewall", "set", "rule", f"name={name}", "new", *settings]
    return str(netsh_path()), ["advfirewall", "firewall", "add", "rule", f"name={name}", *settings]


def _rule_exists(name: str, label: str) -> bool:
    """查询规则不需要管理员权限。查询失败按"不存在"处理（随后新建）。"""
    from ..external_process import system_dll_directory

    try:
        with system_dll_directory():
            result = subprocess.run(
                [str(netsh_path()), "advfirewall", "firewall", "show", "rule", f"name={name}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=15)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("查询%s防火墙规则失败：%s", label, error)
        return False


def rule_exists(port: int) -> bool:
    return _rule_exists(rule_name(port), "热点")


def lan_rule_exists(port: int) -> bool:
    return _rule_exists(lan_rule_name(port), "局域网")


def run_elevated(program: str, arguments: list[str]) -> int:
    """以管理员身份运行一个程序并等它结束，返回退出码；用户取消 UAC 返回 1223。

    阻塞调用（要等用户在 UAC 弹窗里确认），请在后台线程里调用。
    """
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR),
                    ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC, SW_HIDE = 0x40, 0x100, 0
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = (ctypes.POINTER(SHELLEXECUTEINFOW),)
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = program
    info.lpParameters = subprocess.list2cmdline(arguments)
    info.lpDirectory = str(Path(program).parent)
    info.nShow = SW_HIDE                     # netsh 是命令行程序，不弹黑框；UAC 确认框照常显示
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        return ERROR_CANCELLED if error == ERROR_CANCELLED else (error or 1)
    if not info.hProcess:
        return 1
    try:
        kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            return 1
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)


def _repair_rule(kind: str, port: int, exists: bool, command) -> int:
    program, arguments = command(port, exists=exists)
    log.info("%s防火墙修复：%s规则（端口 %d），等待管理员确认", kind, "更新" if exists else "新建", port)
    code = run_elevated(program, arguments)
    if code == 0:
        log.info("%s防火墙规则已%s（端口 %d）", kind, "更新" if exists else "添加", port)
    elif code == ERROR_CANCELLED:
        log.info("用户取消了管理员确认，防火墙未修改")
    else:
        log.warning("%s防火墙修复失败，netsh 退出码 %d", kind, code)
    return code


def repair_hotspot_rule(port: int) -> int:
    """新建或更新热点入站规则。返回 0 成功 / 1223 用户取消 / 其他为失败码。"""
    return _repair_rule("热点", port, rule_exists(port), repair_command)


def repair_lan_rule(port: int) -> int:
    """新建或更新局域网放行规则，不修改旧热点规则。返回值同 repair_hotspot_rule。"""
    port = _check_port(port)
    return _repair_rule("局域网", port, lan_rule_exists(port), lan_rule_command)
