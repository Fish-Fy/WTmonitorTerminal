"""War Thunder 战术小地图终端 - 入口。"""
import logging
import shutil
import sys
from pathlib import Path

log = logging.getLogger("wt.main")


def app_root() -> Path:
    """程序根目录: 源码运行时是 main.py 所在目录, 打包成 exe 后是 **exe 所在目录**。

    冻结后 `__file__` 指向 PyInstaller 的临时解包目录(_MEIPASS), 那里只读且每次重启都变 ——
    config.yaml 与 data/(底图/方案/偏好) 必须跟着 exe 放在一起才写得进去、才带得走。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_root() -> Path:
    """**只读资源**目录(图标等): 打包后在 _MEIPASS 里; 源码运行时就是项目根。"""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else ROOT


def ensure_config() -> Path:
    """保证 exe 旁边有一份可编辑的 config.yaml: 首次运行从包内拷出来。"""
    cfg = ROOT / "config.yaml"
    bundled = resource_root() / "config.yaml"
    if not bundled.is_file():
        bundled = resource_root() / "config.example.yaml"
    if not cfg.is_file():
        if bundled.is_file() and bundled != cfg:
            try:
                shutil.copyfile(bundled, cfg)
                log.info("首次运行：已从 %s 生成 config.yaml", bundled.name)
            except OSError as error:
                # 拷不出来就用包内那份(只读), 不阻断启动
                log.warning("无法在程序目录生成 config.yaml：%s", error)
    return cfg if cfg.is_file() else bundled


ROOT = app_root()
sys.path.insert(0, str(ROOT))


def update_ui_version(version: str | None) -> str | None:
    """日常源码快捷方式沿用只读更新日志，正式包只认随包版本。"""
    if not getattr(sys, "frozen", False) and "--daily" in sys.argv[1:]:
        return "v9.9.9"
    return version


def _tell_update_in_progress() -> None:
    """还没读配置、不知道界面语言：中英双语提示一句。没有 Qt 时只留日志。"""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
        QMessageBox.information(None, "WTMonitorTerminal",
                                "正在安装更新，完成后会自动打开新版本，请稍候。\n"
                                "An update is being installed. The new version will open when it finishes.")
    except Exception:                      # noqa: BLE001 - 提示失败不影响退出
        pass


def main() -> int:
    from src.update_finish import FINISH_FLAG
    if FINISH_FLAG in sys.argv[1:]:
        # 自动更新：本进程是 stage 里的新版本，只负责替换文件后启动正式位置的新版。
        # 不初始化主日志，避免占用实例锁让新版误判为多开。
        from src.update_finish import run
        return run()

    # 日志必须最先初始化：之后任何导入失败、配置错误、未捕获异常都能落到 logs/ 里。
    from src import diagnostics
    diagnostics.setup_logging(ROOT)
    if not diagnostics.register_instance(ROOT):
        # 更新正在替换程序文件：这次启动直接退出，等安装完成后它会自己打开新版本。
        _tell_update_in_progress()
        return 0
    diagnostics.check_dependencies()

    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow
    from src.ui.theme import app_qss
    from src.config import load_config
    from src.agent.bundled_maps import install_cologne, install_sun_city, install_task_crops
    from src.updater import mark_started, read_version

    resources = resource_root()
    version = read_version(resources) if getattr(sys, "frozen", False) else None
    diagnostics.log_version(version)
    config_path = ensure_config()
    cfg = load_config(config_path)
    diagnostics.apply_log_settings(cfg.logging)
    diagnostics.install_qt_message_handler()
    app = QApplication(sys.argv)
    app.setApplicationName("WTMonitorTerminal")
    _icon = resource_root() / "assets" / "app.ico"
    if not _icon.is_file():
        _icon = ROOT / "assets" / "app.ico"
    if _icon.is_file():                    # 窗口/任务栏图标(与 exe 图标同一个文件)
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(str(_icon)))
    app.setStyleSheet(app_qss())          # 战术深色 HUD(用户 2026-10-07 定稿), 只动外壳
    checks = diagnostics.run_startup_checks(root=ROOT, resources=resources, config_path=config_path,
                                            cfg=cfg, data_root=ROOT / cfg.data_dir)
    install_sun_city(ROOT / cfg.data_dir, resources)
    install_cologne(ROOT / cfg.data_dir, resources)
    install_task_crops(ROOT / cfg.data_dir, resources)
    win = MainWindow(cfg, root=ROOT, update_resources=resources, update_version=update_ui_version(version),
                     diagnostic_version=version or "source")
    app.aboutToQuit.connect(win.phone_mirror.stop)
    app.aboutToQuit.connect(diagnostics.mark_clean_exit)
    monitor = diagnostics.start_runtime_monitor(app, data_root=ROOT / cfg.data_dir, poller=lambda: win.poller)  # noqa: F841 刷新重连会换新线程
    win.show()
    from PySide6.QtCore import QTimer
    from src.i18n import tr

    def notify_started():
        log.info("启动完成，耗时 %d ms", diagnostics.uptime_ms())
        problems = [c for c in checks if c.status in (diagnostics.WARN, diagnostics.ERROR)]
        if problems:
            win.statusBar().showMessage(tr("启动自检发现 {0} 个问题，详见 logs 文件夹中的日志", len(problems)), 15000)
        notes = mark_started()
        if getattr(sys, "frozen", False):
            from threading import Thread
            from src.updater import cleanup_finished_updates
            Thread(target=cleanup_finished_updates, args=(ROOT,), name="update-cleanup", daemon=True).start()
        if notes is not None and win.update_button is not None:
            win.update_button.report_installed(notes)

    QTimer.singleShot(0, notify_started)
    code = app.exec()
    diagnostics.mark_clean_exit(code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
