"""离线自测: 轰炸目标吸附 bombing_point + 角度解算（不需要游戏）。"""
from __future__ import annotations

import os
import sys

# 无显示服务器的 CI 上也能跑: 必须在建 QApplication 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from src.agent.mapinfo import MapInfo
from src.agent.telemetry import Attitude, StateSample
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


def bomb_point(x, y):
    return MapObj(type="bombing_point", icon="bombing_point", color="#fa0C00", x=x, y=y)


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
    mv.set_attitude(Attitude(valid=True, vario=0.0))
    mv.set_telemetry(StateSample(valid=True, altitude_m=500.0, tas_kmh=720.0))

    target = (0.70, 0.40)

    # 两帧正北位移 ⇒ 航向 0°；目标在正东 ⇒ 应显示「右 90°」
    mv.set_map_objects([player(0.5, 0.42), bomb_point(*target)])
    mv.set_map_objects([player(0.5, 0.40), bomb_point(*target)])
    assert len(mv.bombing_points()) == 1, mv.bombing_points()

    pt = mv.mapFromScene(QPointF(target[0] * 512, target[1] * 512))
    mv._set_bomb_target_at(pt)
    print("picked:", mv._bomb_target, "attached:", mv._bomb_attached)
    assert mv._bomb_attached, "点轰炸点附近没有吸附"
    assert abs(mv._bomb_target[0] - target[0]) < 1e-6 and abs(mv._bomb_target[1] - target[1]) < 1e-6

    marker = mv._bomb_items[0]
    print("标签:", repr(marker.info_text()))
    assert marker.info_text() == "轰炸点 · 20.0 km · 右 90°", marker.info_text()
    assert mv._bomb_guides, "没有画引导线"
    print("投放倒计时(侧向):", repr(marker.time_text()))
    assert marker.time_text() == "", marker.time_text()   # 速度垂直于目标方向 -> 不显示

    # 目标改到正北、航向正北 ⇒ 应显示「已对准」且线变绿
    mv.set_map_objects([player(0.5, 0.42), bomb_point(0.5, 0.30)])
    mv.set_map_objects([player(0.5, 0.40), bomb_point(0.5, 0.30)])
    pt = mv.mapFromScene(QPointF(0.5 * 512, 0.30 * 512))
    mv._set_bomb_target_at(pt)
    assert mv._bomb_attached
    print("标签:", repr(marker.info_text()))
    assert marker.info_text() == "轰炸点 · 10.0 km · 已对准", marker.info_text()
    assert mv._bomb_guides[0].pen().color().name() == "#63e68a", mv._bomb_guides[0].pen().color().name()
    # 10 km / 200 m/s = 50 s, 500 m 落弹 ~10.1 s -> 投放倒计时 ~39.9 s
    print("投放倒计时:", repr(marker.time_text()))
    assert marker.time_text() == "投放 ~39.9 s", marker.time_text()

    # 目标太近/已飞过投放点 -> 负数文案
    mv.set_map_objects([player(0.5, 0.42), bomb_point(0.5, 0.39)])
    mv.set_map_objects([player(0.5, 0.40), bomb_point(0.5, 0.39)])
    pt = mv.mapFromScene(QPointF(0.5 * 512, 0.39 * 512))
    mv._set_bomb_target_at(pt)
    print("已过:", repr(marker.time_text()))
    assert marker.time_text().startswith("已过投放点 "), marker.time_text()

    # 低空低速: 飞行时间远超落弹时间 -> 封顶文案
    mv.set_telemetry(StateSample(valid=True, altitude_m=33.0, tas_kmh=18.0))
    mv.set_map_objects([player(0.5, 0.42), bomb_point(0.5, 0.30)])
    mv.set_map_objects([player(0.5, 0.40), bomb_point(0.5, 0.30)])
    pt = mv.mapFromScene(QPointF(0.5 * 512, 0.30 * 512))
    mv._set_bomb_target_at(pt)
    print("封顶:", repr(marker.time_text()))
    assert marker.time_text() == ">999 s", marker.time_text()

    # 没有高度 -> 不显示
    mv.set_telemetry(StateSample(valid=True, altitude_m=None, tas_kmh=720.0))
    mv.set_map_objects([player(0.5, 0.42), bomb_point(0.5, 0.30)])
    mv.set_map_objects([player(0.5, 0.40), bomb_point(0.5, 0.30)])
    assert marker.time_text() == "", marker.time_text()

    # 空地点击（远离轰炸点）不应附着
    pt = mv.mapFromScene(QPointF(0.2 * 512, 0.8 * 512))
    mv._set_bomb_target_at(pt)
    print("free pick attached:", mv._bomb_attached, mv._bomb_target)
    assert not mv._bomb_attached
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
