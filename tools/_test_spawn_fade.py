"""界面自测: 本人图标靠近出生点剪影时剪影变淡，鼠标靠近不变（不需要游戏）。"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.agent.mapinfo import MapInfo
from src.agent.mapobj import MapObj
from src.config import load_config
from src.ui.main_window import MainWindow

SPAWNS = [MapObj(type="respawn_base_tank", icon="respawn_base_tank", color="#3b8fe0", x=0.30, y=0.50),
          MapObj(type="respawn_base_tank", icon="respawn_base_tank", color="#3b8fe0", x=0.70, y=0.50)]


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = tempfile.mkdtemp(prefix="wtm-fade-")
    cfg = replace(load_config(ROOT / "config.yaml"), data_dir=tmp, config_blk_path="")
    with patch("src.ui.main_window.Poller.start"):
        win = MainWindow(cfg, root=ROOT)
    win.resize(1100, 760)
    win.show()
    win._show_sidebar("map")
    app.processEvents()

    img = QImage(1024, 1024, QImage.Format_RGB32)
    img.fill(QColor("#3d4f3a"))
    view = win.map_view
    view.load_image(img, new_scene=True, map_info=MapInfo(
        valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0),
        grid_steps=(100000.0, 100000.0)))
    view.set_online(True)

    def frame(x: float, y: float) -> list[float]:
        view.set_map_objects(SPAWNS + [MapObj(type="tank", icon="player", color="yellow", x=x, y=y)])
        app.processEvents()
        return opacities()

    def opacities() -> list[float]:
        items = sorted((it for it in view._obj_items if it.data(0) == "spawn"), key=lambda it: it.pos().x())
        return [round(it.opacity(), 2) for it in items]

    far = frame(0.50, 0.90)
    print("本人远离:", far)
    assert far == [1.0, 1.0], far

    near = frame(0.305, 0.505)
    print("本人压在左出生点:", near)
    assert near[0] <= 0.25 and near[1] == 1.0, near

    frame(0.50, 0.90)
    right = view.mapFromScene(SPAWNS[1].x * view._img_w, SPAWNS[1].y * view._img_h)
    QTest.mouseMove(view.viewport(), right + QPoint(4, 2))
    app.processEvents()
    hover = opacities()
    print("鼠标停在右出生点(不应淡化):", hover)
    assert hover == [1.0, 1.0], hover

    close = frame(0.31, 0.50)
    print("本人离左出生点约 0.01 图宽:", close)
    assert close[0] <= 0.25, close
    # 阈值按屏幕像素算：放大后同样的地图距离在屏幕上变远，不等下一帧也要重算。
    view.apply_wheel_zoom(view._zoom * 4)
    app.processEvents()
    zoomed = opacities()
    print("放大 4 倍后:", zoomed)
    assert close[0] < zoomed[0] <= 1.0 and zoomed[1] == 1.0, zoomed

    view.set_map_objects([])
    app.processEvents()
    stale = opacities()
    print("非实时帧:", stale)
    assert all(value <= 0.55 for value in stale), stale
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
