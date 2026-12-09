"""真机自测: 连 8111，抓 F-15EX 的姿态估算结果与姿态仪截图。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from src.config import load_config
from src.ui.main_window import MainWindow


def main() -> None:
    app = QApplication.instance() or QApplication([])
    cfg = load_config(ROOT / "config.yaml")
    win = MainWindow(cfg, ROOT)
    win.resize(1500, 950)
    win.show()
    out = ROOT / "out"

    def snap() -> None:
        ov = win.map_view.overlay
        print("raw   :", win._att_raw)
        print("state :", win._st_sample)
        print("est   :", ov._att)
        print("shown : pitch %+.2f roll %+.2f heading %.1f stale=%s" % (
            ov._shown_pitch, ov._shown_roll, ov._shown_heading or 0.0, ov.stale))
        win.grab().save(str(out / "live_att_window.png"))
        ov.grab().save(str(out / "live_att_panel.png"))
        app.quit()

    QTimer.singleShot(6000, snap)
    app.exec()


if __name__ == "__main__":
    main()
