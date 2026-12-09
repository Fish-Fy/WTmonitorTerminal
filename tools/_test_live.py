"""实机自测: 连 8111 抓一帧真实地图对象, 检查火控距离/转向标签（需要游戏在跑）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from src.config import load_config
from src.ui.main_window import MainWindow

OUT = ROOT / "out"


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow(load_config(ROOT / "config.yaml"), root=ROOT)
    win.show()
    win._show_sidebar("map")

    state = {"t": 0}

    def tick():
        state["t"] += 1
        mv = win.map_view
        if mv._last_objs and mv._base is not None:
            items = mv._fire_control_items
            print("objects:", len(mv._last_objs), "fire control:", len(items))
            if items:
                print("marker:", items[0].info_text())
                win.set_ccrp_turn_hint(True)
                app.processEvents()
                print("with hint:", items[0].info_text())
            out = OUT
            out.mkdir(exist_ok=True)
            win.grab().save(str(out / "live_fire_control.png"))
            mv.grab().save(str(out / "live_map.png"))
            win.close()
            os._exit(0)
        if state["t"] > 60:
            print("timeout waiting for objects")
            win.close()
            os._exit(2)

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(250)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
