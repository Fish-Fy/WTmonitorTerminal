"""界面自测: 侧栏勾选框 + 中键设置/清除火控点（不需要游戏）。"""
from __future__ import annotations

import os
import sys

# 无显示服务器的 CI 上也能跑: 必须在建 QApplication 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
from dataclasses import replace
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

from src.agent.mapinfo import MapInfo
from src.agent.mapobj import MapObj
from src.config import load_config
from src.ui.main_window import MainWindow


def find(widgets, text):
    return [w for w in widgets if w.text() == text]


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = tempfile.mkdtemp(prefix="wtm-ui-")
    cfg = replace(load_config(ROOT / "config.yaml"), data_dir=tmp, config_blk_path="")
    with patch("src.ui.main_window.Poller.start"):
        win = MainWindow(cfg, root=ROOT)
    win.show()
    win._show_sidebar("map")
    app.processEvents()

    # 给地图视图塞一张假底图（离线时没有真地图）
    img = QImage(512, 512, QImage.Format_RGB32)
    img.fill(QColor("#33475b"))
    win.map_view.load_image(img, new_scene=True, map_info=MapInfo(
        valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0),
        grid_steps=(100000.0, 100000.0)))
    win.map_view.set_online(True)
    win.map_view.set_map_objects([MapObj(type="aircraft", icon="player",
                                         color="yellow", x=0.5, y=0.5)])
    app.processEvents()

    checks = find(win.findChildren(QCheckBox), "显示偏离目标角度")
    assert checks, "侧栏没有「显示偏离目标角度」勾选框"
    chk = checks[0]
    print("勾选框初始:", chk.isChecked(), "prefs:", win.ui_prefs.ccrp_turn_hint)
    chk.click()
    app.processEvents()
    print("勾选后:", chk.isChecked(), "prefs:", win.ui_prefs.ccrp_turn_hint,
          "map_view:", win.map_view.ccrp_turn_hint())
    assert win.ui_prefs.ccrp_turn_hint and win.map_view.ccrp_turn_hint()

    # 侧栏不该再有「选择轰炸目标」按钮了（改中键）
    assert not [b for b in win.findChildren(QPushButton) if "选择轰炸目标" in b.text()], \
        "侧栏还留着「选择轰炸目标」按钮"

    vp = win.map_view.viewport()
    centre = QPoint(vp.width() // 2, vp.height() // 2)
    QTest.mouseClick(vp, Qt.MouseButton.MiddleButton, pos=centre)
    app.processEvents()
    target = win.map_view.bomb_target()
    print("中键点击后 target:", target, "items:", len(win.map_view._bomb_items))
    assert target is not None and 0.3 < target[0] < 0.7, target
    assert win.map_view._bomb_items, "地图上没有画出火控点"

    # 再点同一个点 = 清除
    QTest.mouseClick(vp, Qt.MouseButton.MiddleButton, pos=centre)
    app.processEvents()
    print("再点一次后 target:", win.map_view.bomb_target())
    assert win.map_view.bomb_target() is None
    assert not win.map_view._bomb_items

    # 拖拽（超过 startDragDistance）= 平移，不该落点
    a = QPoint(vp.width() // 2, vp.height() // 2)
    b = QPoint(a.x() + QApplication.startDragDistance() + 30, a.y() + 40)
    QTest.mousePress(vp, Qt.MouseButton.MiddleButton, pos=a)
    QTest.mouseMove(vp, b)
    QTest.mouseRelease(vp, Qt.MouseButton.MiddleButton, pos=b)
    app.processEvents()
    print("中键拖拽后 target:", win.map_view.bomb_target())
    assert win.map_view.bomb_target() is None, "拖动地图时不该设置火控点"

    # 单击 -> 再按 Esc 清掉
    QTest.mouseClick(vp, Qt.MouseButton.MiddleButton, pos=QPoint(a.x() + 40, a.y() + 40))
    app.processEvents()
    assert win.map_view.bomb_target() is not None
    # 离屏测试里键事件不会经焦点代理送达，直接调处理函数验证 Esc 逻辑
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    win.map_view.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                         Qt.KeyboardModifier.NoModifier))
    app.processEvents()
    print("Esc 后 target:", win.map_view.bomb_target())
    assert win.map_view.bomb_target() is None

    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    win.grab().save(str(out / "ui_fire_control.png"))
    win.close()
    app.processEvents()
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
