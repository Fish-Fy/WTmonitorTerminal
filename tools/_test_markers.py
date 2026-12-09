"""离线自测: CCRP 距离/转向标签 + 轰炸目标标记（不需要游戏）。"""
from __future__ import annotations

import os
import sys

# 无显示服务器的 CI 上也能跑: 必须在建 QApplication 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from src.agent.mapinfo import MapInfo
from src.agent.mapobj import MapObj
from src.i18n import set_language
from src.ui.map_view import MapView


class FakeWin:
    cfg = None
    _map_locked = False

    def persist_schemes(self):
        return True


def player(x, y):
    return MapObj(type="aircraft", icon="player", color="yellow", x=x, y=y)


def poi(x, y):
    return MapObj(type="point_of_interest", icon="point_of_interest", color="red", x=x, y=y)


def frame(mv, px, py, tx, ty):
    mv.set_map_objects([player(px, py), poi(tx, ty)])


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_language("zh-CN")   # 断言的是中文文案, 不随系统语言变
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    mv.set_online(True)

    info = MapInfo(valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0),
                   grid_steps=(100000.0, 100000.0),
                   map_min=(-50000.0, -50000.0), map_max=(50000.0, 50000.0))
    img = QImage(512, 512, QImage.Format_RGB32)
    img.fill(QColor("#33475b"))
    mv.load_image(img, new_scene=True, map_info=info)

    # 两帧位移: (0.5,0.62) → (0.5,0.60) = 正北 ⇒ 航向 0°
    frame(mv, 0.5, 0.62, 0.5, 0.40)
    frame(mv, 0.5, 0.60, 0.5, 0.40)

    assert mv._fire_control_items, "没有生成火控标记"
    marker = mv._fire_control_items[0]
    text = marker.info_text()
    print("目标正北:", repr(text))
    assert text.startswith("20.0 km"), text

    mv.set_ccrp_turn_hint(True)
    text = marker.info_text()
    print("勾选转向(正北):", repr(text))
    assert "已对准" in text, text

    frame(mv, 0.5, 0.60, 0.70, 0.60)          # 正东 ⇒ 右 90°
    text = mv._fire_control_items[0].info_text()
    print("目标正东:", repr(text))
    assert "右" in text and "90" in text, text

    frame(mv, 0.5, 0.60, 0.30, 0.60)          # 正西 ⇒ 左 90°
    text = mv._fire_control_items[0].info_text()
    print("目标正西:", repr(text))
    assert "左" in text and "90" in text, text

    mv.set_bomb_target(0.5, 0.40)
    assert mv._bomb_items, "没有生成轰炸目标标记"
    bomb_text = mv._bomb_items[0].info_text()
    print("轰炸目标距离:", repr(bomb_text))
    assert bomb_text.startswith("20.0 km"), bomb_text
    assert mv.bomb_target() == (0.5, 0.40)

    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    mv.grab().save(str(out / "markers_test.png"))
    print("scale:", mv._metres_per_pixel())
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
