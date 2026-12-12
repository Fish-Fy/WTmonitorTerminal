"""二轮评审回归：多实例登记 / 日志文件被占用 / 脱敏 / 配置 .inf / ui_state 根类型 / 更新窗口失败。

任何一项失败都以非 0 退出码结束。需要独立进程状态的项（日志初始化、实例锁）在子进程里跑。
用法：python tools/_test_review_fixes.py
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILURES: list[str] = []


def check(condition: bool, name: str, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f"  ({detail})" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def child_env(local: Path) -> dict:
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(local)
    env["PYTHONPATH"] = str(ROOT)
    env.pop("WT_UPDATE_LAUNCH", None)
    return env


# 子进程：初始化日志 + 登记实例，打印结果后等 stdin 关闭再退出（相当于一个运行中的终端）
HOLDER = textwrap.dedent("""
    import os, sys
    from pathlib import Path
    from src import diagnostics
    root = Path(sys.argv[1])
    diagnostics.setup_logging(root)
    ok = diagnostics.register_instance(root)
    print("registered" if ok else "refused", os.getpid(), diagnostics.is_secondary_instance(), flush=True)
    sys.stdin.read()
""")


def start_holder(root: Path, local: Path, extra_env: dict | None = None):
    env = child_env(local)
    env.update(extra_env or {})
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(root)], env=env, cwd=str(ROOT),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    line = proc.stdout.readline().strip()
    return proc, line


def stop(proc) -> None:
    try:
        proc.stdin.close()
    except OSError:
        pass
    proc.wait(10)


def wait_not_running(diagnostics, root: Path, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while diagnostics.instance_running(root):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def test_instances(tmp: Path) -> None:
    from src import diagnostics

    root, local = tmp / "inst-a", tmp / "local-a"
    root.mkdir()
    procs = [start_holder(root, local) for _ in range(3)]
    check(all(line.startswith("registered") for _, line in procs), "三个实例都能启动", str([l for _, l in procs]))
    check(procs[0][1].endswith("False") and all(l.endswith("True") for _, l in procs[1:]),
          "先启动的写主日志、其余写会话日志", str([l for _, l in procs]))
    check(diagnostics.instance_running(root), "三个实例运行中 → 检测到")
    stop(procs[0][0])
    time.sleep(0.3)
    check(diagnostics.instance_running(root), "主实例退出后仍检测到其余两个实例（原问题）")
    stop(procs[1][0])
    time.sleep(0.3)
    check(diagnostics.instance_running(root), "只剩一个次实例 → 仍检测到")
    stop(procs[2][0])
    check(wait_not_running(diagnostics, root), "全部退出 → 不再检测到，残留登记被清掉")
    left = list((root / diagnostics.INSTANCE_DIR).glob("*.lock"))
    check(not left, "退出后 .instances 里没有残留", str(left))


def test_shared_fallback(tmp: Path) -> None:
    """两个程序目录都不可写（logs、.instances 都占成同名文件），日志都落到同一个 LOCALAPPDATA。"""
    from src import diagnostics

    local = tmp / "local-shared"
    roots = [tmp / "shared-a", tmp / "shared-b"]
    for root in roots:
        root.mkdir()
        (root / "logs").write_text("not a dir")
        (root / diagnostics.INSTANCE_DIR).write_text("not a dir")
    old = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(local)
    try:
        dirs_a, dirs_b = diagnostics._instance_dirs(roots[0]), diagnostics._instance_dirs(roots[1])
        check(dirs_a[1] != dirs_b[1], "不同程序目录的回退登记位置不同")
        proc, line = start_holder(roots[0], local)
        check(line.startswith("registered"), "A 目录实例启动", line)
        check((local / diagnostics.APP_NAME / "logs").is_dir(), "A 的日志确实落到共享回退目录")
        check(diagnostics.instance_running(roots[0]), "A 目录：检测到 A 的实例")
        check(not diagnostics.instance_running(roots[1]), "B 目录：不会被 A 的实例挡住更新（原问题）")
        stop(proc)
        check(wait_not_running(diagnostics, roots[0]), "A 退出后 A 目录不再检测到")
    finally:
        if old is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old


def test_update_exclusion(tmp: Path) -> None:
    from src import diagnostics
    from src.update_finish import LOCK_FILE, _lock_exclusive

    root, local = tmp / "upd", tmp / "local-upd"
    root.mkdir()
    lock = _lock_exclusive(root / LOCK_FILE)
    try:
        check(diagnostics.update_in_progress(root), "持有更新锁 → update_in_progress")
        proc, line = start_holder(root, local)
        check(line.startswith("refused"), "更新安装中启动新实例 → 拒绝", line)
        stop(proc)
        check(wait_not_running(diagnostics, root), "被拒绝的实例不留登记")
        proc, line = start_holder(root, local, {"WT_UPDATE_LAUNCH": "1"})
        check(line.startswith("registered"), "安装程序启动的新版本（WT_UPDATE_LAUNCH）不受限制", line)
        stop(proc)
    finally:
        lock.close()
    check(not diagnostics.update_in_progress(root), "释放更新锁后 → 不再算安装中")


LOCKED_LOG = textwrap.dedent("""
    import os, sys, logging
    from pathlib import Path
    root, name = Path(sys.argv[1]), sys.argv[2]
    target = root / "logs" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        # 共享模式 0：独占打开，模拟被杀软/编辑器占住
        handle = k32.CreateFileW(str(target), 0x40000000, 0, None, 4, 0x80, None)
        assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    else:
        target.mkdir()       # 非 Windows 没有独占打开：用同名目录让 open 失败
    from src import diagnostics
    try:
        directory = diagnostics.setup_logging(root)
    except Exception as error:
        print("raised", type(error).__name__, flush=True)
        raise SystemExit(0)
    logging.getLogger("wt.test").warning("hello")
    for h in logging.getLogger().handlers:
        h.flush()
    print("ok", directory, flush=True)
""")


def test_locked_logs(tmp: Path) -> None:
    for name in ("wtmonitor.log", "errors.log"):
        root, local = tmp / f"locked-{name}", tmp / f"local-{name}"
        root.mkdir()
        result = subprocess.run([sys.executable, "-c", LOCKED_LOG, str(root), name], env=child_env(local),
                                cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        out = result.stdout.strip()
        check(out.startswith("ok"), f"{name} 被占用 → 启动不抛异常", out + result.stderr[-300:])
        if out.startswith("ok"):
            directory = Path(out.split(" ", 1)[1])
            check(directory != root / "logs", f"{name} 被占用 → 换到下一个日志目录", str(directory))
            check((directory / "errors.log").is_file() and "hello" in (directory / "errors.log").read_text("utf-8"),
                  f"{name} 被占用 → 新目录里能正常写日志")
            # 先打开成功的那个日志文件必须已经关掉（Windows 上仍被打开的文件不能改名），锁也要放掉
            held = []
            for other in (root / "logs").iterdir():
                if other.name == name:
                    continue
                try:
                    moved = other.with_name(other.name + ".moved")
                    os.replace(other, moved)
                    os.replace(moved, other)
                except OSError:
                    held.append(other.name)
            check(not held, f"{name} 被占用 → 原目录里先打开的文件和锁都已释放", str(held))


def test_privacy(tmp: Path) -> None:
    from src import diagnostics

    home = str(Path.home())
    escaped = repr(home)[1:-1] if os.name == "nt" else home.replace("/", "\\\\")
    text = (f"open {home}{os.sep}x.txt | {PermissionError(13, 'denied', home + os.sep + 'a.log')!s} | "
            f"repr {home!r} | lan 192.168.1.23:8111 10.1.2.3 172.20.0.5 100.100.1.1 169.254.3.4 fe80::1%12 "
            f"| keep 127.0.0.1:8111 0.0.0.0 Windows-10-10.0.22631-SP0 build 10.0.22631.4602 v1.2.0 8.8.8.8.")
    saved = diagnostics._HOME_PATTERNS
    if os.name != "nt":
        diagnostics._HOME_PATTERNS = saved + diagnostics._home_patterns(escaped, False)
    out = diagnostics.scrub(text)
    diagnostics._HOME_PATTERNS = saved
    check(home not in out and home.replace("\\", "\\\\") not in out, "用户目录（含转义形式）被替换", out)
    for addr in ("192.168.1.23", "10.1.2.3", "172.20.0.5", "100.100.1.1", "169.254.3.4", "fe80::1"):
        check(addr not in out, f"局域网地址 {addr} 被隐去", out)
    for keep in ("127.0.0.1:8111", "0.0.0.0", "10.0.22631-SP0", "10.0.22631.4602", "v1.2.0"):
        check(keep in out, f"保留诊断需要的 {keep}", out)
    # 合成的 Windows 主目录：同一行里原大小写和另一种大小写、普通和转义形式（Codex R2-1）
    diagnostics._HOME_PATTERNS = diagnostics._home_patterns("C:\\Users\\ReviewUser", True)
    try:
        line = ("C:\\Users\\ReviewUser\\one ; c:\\uSERS\\rEVIEWuSER\\two ; "
                "'C:\\\\Users\\\\ReviewUser\\\\x' 'c:\\\\users\\\\reviewuser\\\\y' ; c:/users/REVIEWUSER/z")
        formatter = diagnostics.MaskingFormatter("%(message)s")
        record = logging.LogRecord("wt.test", logging.ERROR, __file__, 1, line, None, None)
        masked = formatter.format(record)
        check("reviewuser" not in masked.lower() and masked.count("~") == 5,
              "同一行混合大小写/转义的主目录全部替换（经 MaskingFormatter）", masked)
    finally:
        diagnostics._HOME_PATTERNS = saved
    # 本地 IPv6：整个 fe80::/10、ULA fc00::/7、压缩写法和网卡后缀（Codex R2-2）
    v6 = "a fe90::1 b febf::1 c fe80:: d fd00:: e fe80::1%12 f fc00::1 g [fd12:3456::abcd]:8111 h FE80::A i fd00:1:2:3:4:5:6:: j fe80:1:2:3:4:5:6::"
    v6_out = diagnostics.scrub(v6)
    for addr in ("fe90::1", "febf::1", "fe80::", "fd00::", "fe80::1", "fc00::1", "fd12:3456::abcd", "FE80::A",
                 "fd00:1:2:3:4:5:6::", "fe80:1:2:3:4:5:6::"):
        check(addr not in v6_out, f"本地 IPv6 {addr} 被隐去", v6_out)
    keep6 = ("lo ::1 any :: [::]:8111 pub 2606:4700::1111 pub2 2606:1:2:3:4:5:6:: "
             "time 12:30:45 mac aa:bb:cc:dd:ee:ff")
    check(diagnostics.scrub(keep6) == keep6, "回环/通配/公网 IPv6、时间、MAC 不误改", diagnostics.scrub(keep6))
    check(diagnostics.host_label("192.168.1.5") == diagnostics.LAN_PLACEHOLDER
          and diagnostics.host_label("127.0.0.1") == "127.0.0.1", "host_label")

    # update.log：真实 _setup_log 路径
    from src import update_finish
    root = tmp / "updlog"
    root.mkdir()
    update_finish._setup_log(root)
    try:
        raise PermissionError(13, "denied", str(Path.home() / "secret.txt"))
    except PermissionError:
        update_finish.log.error("回滚失败 %s 192.168.0.9", Path.home() / "x", exc_info=True)
    for handler in update_finish.log.handlers:
        handler.flush()
    content = (root / "logs" / update_finish.UPDATE_LOG).read_text("utf-8")
    check(home not in content and "192.168.0.9" not in content and "~" in content, "update.log 已脱敏", content[-400:])
    for handler in list(update_finish.log.handlers):
        update_finish.log.removeHandler(handler)
        handler.close()

    # crash.log：faulthandler 写的原文，下次启动时补脱敏
    root, local = tmp / "crash", tmp / "local-crash"
    (root / "logs").mkdir(parents=True)
    (root / "logs" / "crash.log").write_text(f'File "{home}{os.sep}wt{os.sep}main.py", line 1\n', "utf-8")
    run = subprocess.run([sys.executable, "-c", "import sys;from pathlib import Path;from src import diagnostics;"
                          "diagnostics.setup_logging(Path(sys.argv[1]))", str(root)],
                         env=child_env(local), cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    crash = (root / "logs" / "crash.log").read_text("utf-8")
    check(run.returncode == 0 and home not in crash and "~" in crash, "crash.log 下次启动时补脱敏", crash[:200])

    # 诊断报告
    (tmp / "report").mkdir()
    report = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        import sys, logging
        from pathlib import Path
        from src import diagnostics
        root = Path(sys.argv[1])
        diagnostics.setup_logging(root)
        logging.getLogger("wt.test").warning("连接 192.168.3.4 失败：%s", Path.home() / "a")
        (root / ".wt-update-error.txt").write_text("Recovery: " + str(Path.home()) + " 10.0.0.8", "utf-8")
        print(diagnostics.report(root, "1.2.0"))
    """), str(tmp / "report")], env=child_env(tmp / "local-report"), cwd=str(ROOT),
        capture_output=True, text=True, timeout=60)
    body = report.stdout
    check("诊断报告" in body and home not in body and "192.168.3.4" not in body and "10.0.0.8" not in body,
          "诊断报告已脱敏", body[-500:] + report.stderr[-300:])


def test_config_inf(tmp: Path) -> None:
    from src.config import LogCfg, load_config

    default = LogCfg()
    for literal in (".inf", "-.inf", ".nan"):
        path = tmp / f"cfg{literal.replace('.', '_')}.yaml"
        path.write_text(f"logging:\n  backups: {literal}\n  max_file_mb: {literal}\n  crash_max_mb: {literal}\n",
                        encoding="utf-8")
        try:
            cfg = load_config(path)
        except Exception as error:                       # noqa: BLE001
            check(False, f"config {literal} 不崩溃", repr(error))
            continue
        values = (cfg.logging.backups, cfg.logging.max_file_mb, cfg.logging.crash_max_mb)
        check(values == (default.backups, default.max_file_mb, default.crash_max_mb),
              f"config {literal} 回到默认值", str(values))
        check(len([i for i in cfg.load_issues if literal in i or "inf" in i or "nan" in i]) >= 3,
              f"config {literal} 记入 load_issues", str(cfg.load_issues))


def test_uiprefs_root(tmp: Path) -> None:
    from src.agent.uiprefs import UI_STATE_FILE, UiPrefs

    for payload in ("[]", '"text"', "null", "3"):
        data = tmp / f"ui-{abs(hash(payload))}"
        data.mkdir()
        (data / UI_STATE_FILE).write_text(payload, encoding="utf-8")
        prefs = UiPrefs.load(data)
        backups = list(data.glob(UI_STATE_FILE + ".bad-*"))
        check(not getattr(prefs, "read_only", False) and len(backups) == 1
              and backups[0].read_text("utf-8") == payload,
              f"ui_state 根为 {payload} → 备份后用默认值", str([b.name for b in backups]))


NATIVE_QT = textwrap.dedent("""
    import os, sys
    from pathlib import Path
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x8003)      # 不弹系统错误框
    from src import update_finish
    raise SystemExit(update_finish.run())
""")


def test_update_native_qt(tmp: Path) -> None:
    """Qt 平台插件初始化失败会直接终止进程：必须发生在写 accepted 之前，旧版才会留着（Codex R2-3）。"""
    root = tmp / "native-qt"
    work = root / "wt-update-test"
    (work / "stage").mkdir(parents=True)
    env = child_env(tmp / "local-native")
    env.update({"WT_UPDATE_WORK": str(work), "WT_UPDATE_PARENT": str(os.getpid()),
                "QT_QPA_PLATFORM": "wt_invalid_platform", "QT_FORCE_STDERR_LOGGING": "1"})
    result = subprocess.run([sys.executable, "-c", NATIVE_QT], env=env, cwd=str(ROOT),
                            capture_output=True, text=True, timeout=60)
    check(result.returncode != 0, "Qt 原生初始化失败 → 更新器退出", str(result.returncode))
    check(not (work / "accepted").exists(), "Qt 原生初始化失败 → 没写 accepted，旧版不会关闭")


def test_update_window_order() -> None:
    """先建窗口再写 accepted；建窗口抛 Python 异常时无窗口安装，finish() 照常执行。"""
    from src import i18n, update_finish

    events: list[str] = []

    class StubInstaller:
        def __init__(self, *args, **kwargs):
            pass

        def begin(self):
            events.append("begin")

        def finish(self):
            events.append("finish")
            return True

    def fake_window():
        events.append("window")
        return None

    saved = (update_finish.Installer, update_finish._open_progress_window, dict(os.environ))
    update_finish.Installer, update_finish._open_progress_window = StubInstaller, fake_window
    os.environ.update({"WT_UPDATE_WORK": "/nonexistent/wt-update-x", "WT_UPDATE_PARENT": str(os.getpid())})
    try:
        code = update_finish.run()
    finally:
        update_finish.Installer, update_finish._open_progress_window = saved[0], saved[1]
        os.environ.clear()
        os.environ.update(saved[2])
    check(code == 0 and events == ["window", "begin", "finish"], "顺序：建窗口 → 写 accepted → 安装", str(events))

    original = i18n.set_language

    def broken(_value):
        raise RuntimeError("display unavailable")

    i18n.set_language = broken
    try:
        ui = update_finish._open_progress_window()
    finally:
        i18n.set_language = original
    check(ui is None, "建窗口抛异常 → 返回 None（无窗口安装）")
    called: list[bool] = []

    class Stub:
        def finish(self):
            called.append(True)
            return True

    check(update_finish._show_progress(Stub(), None) and called, "无窗口时仍完成安装")


def test_update_completion(tmp: Path) -> None:
    """即使完成标记无法落盘，也应保留已就绪的新版，或重启已恢复的旧版。"""
    from unittest.mock import Mock, patch
    from src import update_finish, updater

    original_write = Path.write_text
    for ready in (False, True):
        root = tmp / f"finish-{ready}"
        work = root / "wt-update-test"
        stage = work / "stage"
        stage.mkdir(parents=True)
        for folder, contents in ((root, b"old"), (stage, b"new")):
            for name in updater.UNITS:
                path = folder / name
                if name in ("_internal", "licenses"):
                    path.mkdir()
                    path = path / "sample"
                path.write_bytes(contents)

        def write(path, *args, **kwargs):
            if path == work / "done":
                raise OSError("completion marker unavailable")
            return original_write(path, *args, **kwargs)

        def launch(signal=None):
            if signal and ready:
                signal.touch()
            return Mock(poll=Mock(return_value=1), returncode=1)

        installer = update_finish.Installer(work, os.getpid())
        installer.parent = Mock()
        installer.parent.wait.return_value = True
        with patch.object(Path, "write_text", write), patch.object(installer, "_start", side_effect=launch) as start:
            result = installer.finish()
        version = b"new" if ready else b"old"
        check(result == ready and (root / updater.EXE).read_bytes() == version
              and (root / "_internal/sample").read_bytes() == version,
              f"完成标记写入失败，程序和运行库保持一致，ready={ready}")
        check(start.call_count == (1 if ready else 2) and (ready or not start.call_args.args),
              f"完成标记写入失败，按启动结果决定是否重启旧版，ready={ready}")


def test_update_preflight(tmp: Path) -> None:
    """使用真实实例锁验证拒绝时机，并验证关闭第二个实例后可以重试。"""
    from src import diagnostics, update_finish

    root = tmp / "preflight"
    work = root / "wt-update-test"
    work.mkdir(parents=True)
    parent, line = start_holder(root, tmp / "local-parent")
    other, _ = start_holder(root, tmp / "local-other")
    try:
        # Windows 虚拟环境的启动器和实际持有登记锁的 Python 进程可能使用不同 PID。
        parent_pid = int(line.split()[1])
        installer = update_finish.Installer(work, parent_pid)
        try:
            installer.begin()
        except update_finish.OtherInstanceRunning:
            check(not (work / "accepted").exists(), "多开拒绝时不关闭原窗口")
        else:
            check(False, "多开必须在通知原窗口前拒绝")
        finally:
            installer.close()
        stop(other)
        check(not diagnostics.update_in_progress(root), "拒绝后释放更新锁")
        retry = update_finish.Installer(work, parent_pid)
        try:
            retry.begin()
            check((work / "accepted").is_file(), "只剩发起更新的实例时允许重试")
        finally:
            retry.close()
    finally:
        if other.poll() is None:
            stop(other)
        stop(parent)


def test_map_inputs(tmp: Path) -> None:
    from types import SimpleNamespace
    from src.agent import mapstatics
    from src.agent.mapinfo import MapInfo
    from src.agent.poller import _pseudo_scene

    frame = {"valid": True, "grid_zero": [0, 0], "grid_size": [4096, 4096]}
    expected = _pseudo_scene(MapInfo(valid=True, grid_size=(4096, 4096)))
    check(expected and _pseudo_scene(MapInfo.from_dict(frame)) == expected, "零原点保持原有场景名")
    for field, value in (("grid_zero", None), ("grid_zero", ["bad", 0]), ("grid_size", [0, 1]),
                         ("grid_size", [float("nan"), 1]), ("grid_size", [True, 2]), ("grid_size", "12")):
        info = MapInfo.from_dict({**frame, field: value})
        check(info.valid and _pseudo_scene(info) is None, f"无效几何跳过场景识别，保留对局状态 {field}={value}")

    objects = [SimpleNamespace(is_player=True, x=0.4, y=0.6)]
    for folder in ("data-a", "data-b"):
        root = tmp / folder
        check(mapstatics.remember(root, "map_test", objects)
              and mapstatics.records_for(root, "map_test"), f"同名场景独立保存到 {folder}")


def main() -> int:
    logging.getLogger().addHandler(logging.NullHandler())
    with tempfile.TemporaryDirectory(prefix="wt-review-") as name:
        tmp = Path(name)
        for test in (test_instances, test_shared_fallback, test_update_exclusion, test_locked_logs,
                     test_privacy, test_config_inf, test_uiprefs_root, test_update_preflight,
                     test_update_completion, test_map_inputs):
            try:
                test(tmp)
            except Exception as error:                   # noqa: BLE001
                check(False, f"{test.__name__} 运行异常", repr(error))
        try:
            test_update_native_qt(tmp)
            test_update_window_order()
        except Exception as error:                       # noqa: BLE001
            check(False, "更新窗口测试运行异常", repr(error))
    print()
    if FAILURES:
        print(f"HAS FAILURES: {len(FAILURES)}")
        for name in FAILURES:
            print("  -", name)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
