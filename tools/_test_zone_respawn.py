"""空战战区残影自测：战区消失后留残影并倒计时，原地或别处刷新后撤掉（不需要游戏）。"""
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

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from src.agent import zone_respawn as zr
from src.agent.mapinfo import MapInfo
from src.agent.mapobj import MapObj
from src.config import load_config
from src.ui import map_view as map_view_module
from src.ui.main_window import MainWindow


def check_tracker() -> None:
    tracker = zr.ZoneRespawnTracker()
    a, b = ("bombing_point", 0.4, 0.3), ("bombing_point", 0.5, 0.3)
    tracker.update([a, b], 0.0)
    tracker.update([a], 1.0)
    assert tracker.ghosts == [], tracker.ghosts                  # 单帧缺失不算
    tracker.update([a], 2.0)
    assert tracker.ghosts == [], tracker.ghosts                  # 缺失还不到 1.5 秒
    tracker.update([a], 2.6)
    assert len(tracker.ghosts) == 1 and abs(tracker.ghosts[0].remaining(2.6) - 238.4) < 1e-9
    tracker.update([a, ("bombing_point", 0.5005, 0.3)], 3.0)      # 原地刷新（坐标取整误差内）
    assert tracker.ghosts == []
    tracker.update([("pillbox", 0.1, 0.1)], 4.0)                 # 碉堡不参与
    assert zr.countdown_text(239.2) == "4:00" and zr.countdown_text(59.0) == "0:59"
    assert zr.countdown_text(0) == "待刷新"
    print("残影判定: OK")


def main() -> int:
    check_tracker()
    clock = [0.0]
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = tempfile.mkdtemp(prefix="wtm-zone-")
    cfg = replace(load_config(ROOT / "config.yaml"), data_dir=tmp, config_blk_path="")
    with patch("src.ui.main_window.Poller.start"):
        win = MainWindow(cfg, root=ROOT)
    win.show()
    app.processEvents()
    img = QImage(1024, 1024, QImage.Format_RGB32)
    img.fill(QColor("#4a5a6a"))
    view = win.map_view
    view.load_image(img, new_scene=True, map_info=MapInfo(
        valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0), grid_steps=(100000.0, 100000.0)))
    view.set_online(True)

    def zone(kind: str, x: float, y: float) -> MapObj:
        return MapObj(type=kind, icon=kind, color="#ff0000", x=x, y=y)

    A, B, C = zone("bombing_point", 0.4, 0.3), zone("bombing_point", 0.5, 0.3), zone("bombing_point", 0.6, 0.3)
    D, E = zone("bombing_point", 0.55, 0.4), zone("bombing_point", 0.45, 0.45)
    F1, F2 = zone("defending_point", 0.45, 0.7), zone("defending_point", 0.55, 0.7)
    me = MapObj(type="aircraft", icon="player", color="yellow", x=0.5, y=0.55)

    def frame(t: float, objs: list[MapObj]) -> None:
        clock[0] = t
        view.set_map_objects(objs + [me])
        app.processEvents()

    def ghosts() -> list[tuple[str, float, float]]:
        return [(g.kind, round(g.x, 2), round(g.y, 2)) for g in view._zone_tracker.ghosts]

    def labels() -> list[str]:
        return [label.text() for label, _ghost in view._zone_ghost_labels]

    with patch.object(map_view_module, "monotonic", lambda: clock[0]):
        frame(0.0, [A, B, C, F1, F2])
        frame(1.0, [A, C, F1, F2])
        assert ghosts() == []
        frame(2.5, [A, C, F1, F2])
        print("B 被炸:", ghosts(), labels())
        assert ghosts() == [("bombing_point", 0.5, 0.3)] and labels() == ["3:59"], labels()
        clock[0] = 62.0
        view._tick_zone_ghosts()
        assert labels() == ["2:59"], labels()
        view.set_map_objects([])                    # 部署界面空帧：残影保留
        app.processEvents()
        assert ghosts() and labels() == ["2:59"]
        frame(63.0, [A, C, F1])
        frame(65.0, [A, C, F1])
        assert ghosts() == [("bombing_point", 0.5, 0.3), ("defending_point", 0.55, 0.7)], ghosts()
        frame(90.0, [A, C, F1, F2])                 # F2 原地刷新
        assert ghosts() == [("bombing_point", 0.5, 0.3)], ghosts()
        frame(200.0, [A, C, D, F1, F2])             # 别处出现新战区，但 B 未到期
        assert ghosts() == [("bombing_point", 0.5, 0.3)], ghosts()
        frame(230.0, [A, D, F1, F2])
        frame(232.0, [A, D, F1, F2])                # C 被炸
        frame(243.0, [A, D, F1, F2])
        print("243 秒:", labels())
        assert labels()[0] == "待刷新", labels()
        frame(250.0, [A, D, E, F1, F2])             # 别处刷新：撤掉已到期的 B
        assert ghosts() == [("bombing_point", 0.6, 0.3)], ghosts()
        frame(600.0, [A, D, E, F1, F2])             # C 在 470 秒到期，再过 2 分钟仍未刷新：撤掉
        assert ghosts() == [], ghosts()
        frame(601.0, [A, D, E, F1, F2])
        view.clear_objects()
        app.processEvents()
        assert ghosts() == [] and not view._zone_ghost_timer.isActive()
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
