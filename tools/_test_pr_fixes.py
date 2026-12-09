"""PR 评审回归: 重连可重复触发 / 断线清掉投放倒计时 / 长方形格子纵向距离不缩水。"""
from __future__ import annotations

import os
import sys

# 无显示服务器的 CI 上也能跑: 必须在建 QApplication 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from src.agent.mapinfo import MapInfo
from src.agent.mapobj import MapObj
from src.agent.telemetry import Attitude, StateSample
from src.ui.main_window import MainWindow
from src.ui.map_view import MapView


class FakeWin:
    cfg = None
    _map_locked = False

    def persist_schemes(self):
        return True


class _Button:
    def __init__(self):
        self.busy = []

    def set_busy(self, value):
        self.busy.append(value)


class _Bar:
    def showMessage(self, *args, **kwargs):
        pass


class _Timer:
    def __init__(self):
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


class _OldPoller:
    def isRunning(self):
        return False

    def wait(self, ms=None):
        return True

    def stop(self):
        pass


class _StuckPoller:
    def isRunning(self):
        return True

    def wait(self, ms=None):
        return False


def test_reconnect_twice() -> None:
    fake = types.SimpleNamespace()
    old = _OldPoller()
    fake._retiring_poller = old
    fake._reconnect_busy_until = 0.0
    fake._reconnect_deadline = 0.0
    fake._reconnect_timer = _Timer()
    fake._online = True
    fake.reconnect_button = _Button()
    fake.created = []
    fake._create_poller = lambda prev=None: fake.created.append(prev)
    fake._refresh_context = lambda: None
    fake.statusBar = lambda: _Bar()

    MainWindow._poll_reconnect(fake)
    assert fake.created == [old], fake.created                        # 旧线程被交接
    assert fake._retiring_poller is None, "重建后没清 _retiring_poller，第二次点刷新会被挡住"
    print("test_reconnect_twice OK")


def test_reconnect_timeout_keeps_old_thread() -> None:
    """旧线程卡住时绝不能起第二个轮询线程, 失败后还要留着引用给 closeEvent。"""
    fake = types.SimpleNamespace()
    old = _StuckPoller()
    fake._retiring_poller = old
    fake._reconnect_busy_until = 0.0
    fake._reconnect_deadline = 0.0
    fake._reconnect_overdue = False
    fake._reconnect_timer = _Timer()
    fake._reconnect_timer.start()
    fake._online = True
    fake.reconnect_button = _Button()
    fake.created = []
    fake._create_poller = lambda prev=None: fake.created.append(prev)
    fake._refresh_context = lambda: None
    fake.statusBar = lambda: _Bar()

    MainWindow._poll_reconnect(fake)
    assert fake.created == [], "旧线程还在跑, 却起了第二个轮询线程"
    assert fake._reconnect_overdue is True
    assert fake._retiring_poller is old

    fake._reconnect_deadline = 0.0          # 宽限一轮后还是超时
    MainWindow._poll_reconnect(fake)
    assert fake.created == [], "超时后仍然起了新线程"
    assert fake._retiring_poller is old, "失败后把旧线程引用丢了, 关闭时等不到它"
    assert fake.reconnect_button.busy and fake.reconnect_button.busy[-1] is False
    assert fake._reconnect_timer.running is False
    print("test_reconnect_timeout_keeps_old_thread OK")


def test_reconnect_after_retired_thread_exited() -> None:
    """超时放弃后旧线程自己退出了: 再点刷新必须放行, 不能永远卡在"正在等待"."""
    fake = types.SimpleNamespace()
    old = _OldPoller()
    fake.poller = old
    fake._retiring_poller = old
    fake._online = False
    fake._reconnect_overdue = True
    fake._reconnect_deadline = 0.0
    fake._reconnect_busy_until = 0.0
    fake._reconnect_timer = _Timer()
    fake.reconnect_button = _Button()
    fake.created = []
    fake._create_poller = lambda prev=None: fake.created.append(prev)
    fake._refresh_context = lambda: None
    fake.statusBar = lambda: _Bar()

    MainWindow.reconnect_now(fake)          # 旧线程已退出 → 不该被挡住
    assert fake._reconnect_timer.running, "旧线程已退出, 刷新按钮却还卡在等待"
    assert fake._retiring_poller is old, "重新排队时丢了对旧线程的引用"

    fake._reconnect_busy_until = 0.0        # 跳过 MIN_BUSY 等待
    MainWindow._poll_reconnect(fake)
    assert fake.created == [None], fake.created   # 离线刷新不接游标
    assert fake._retiring_poller is None
    print("test_reconnect_after_retired_thread_exited OK")


def test_fallback_uses_map_extent_not_grid_size() -> None:
    """备用比例要用底图覆盖范围(map_min/map_max), 不是有效战区 grid_size。"""
    app = QApplication.instance() or QApplication(sys.argv)
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    # 100 km 底图, 有效战区只有 20 km; 老代码拿 20 km ÷ 底图像素
    info = MapInfo(valid=True, grid_zero=(-10000.0, 10000.0), grid_size=(20000.0, 20000.0),
                   grid_steps=(2000.0, 2000.0),
                   map_min=(-50000.0, 50000.0), map_max=(50000.0, -50000.0))
    mv._radio_info = info
    mv._fixed_grid.step = (0.0, 0.0)        # 没有网格标定 → 走备用比例
    mv._img_w = mv._img_h = 1000
    scale = mv._metres_per_pixel()
    assert scale is not None
    mx, my = scale
    assert abs(mx - 100.0) < 1e-6, f"x 比例 {mx}（旧算法 20000/1000=20 m/px）"
    assert abs(my - 100.0) < 1e-6, f"y 比例 {my}"
    player = MapObj(type="aircraft", icon="player", color="yellow", x=0.10, y=0.50)
    distance = mv._distance_m(player, 0.20, 0.50)   # 100 px
    assert distance is not None and abs(distance - 10000.0) < 1e-6, f"距离 {distance}"
    assert mv._format_distance(distance) == "10.0 km", mv._format_distance(distance)
    print("test_fallback_uses_map_extent_not_grid_size OK", (mx, my), mv._format_distance(distance))


def test_bogus_map_extent_ignored() -> None:
    """map_min/max 还是默认 ±2048(比 grid_size 小)时, 不能拿它当底图范围。"""
    app = QApplication.instance() or QApplication(sys.argv)
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    info = MapInfo(valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0),
                   grid_steps=(1000.0, 1000.0))          # map_min/max 留默认 ±2048
    mv._radio_info = info
    mv._fixed_grid.step = (0.0, 0.0)
    mv._img_w = mv._img_h = 1000
    scale = mv._metres_per_pixel()
    assert scale == (100.0, 100.0), scale                    # 用 grid_size 兜底, 不是 4096/1000
    print("test_bogus_map_extent_ignored OK", scale)


def test_offline_clears_countdown() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    mv.set_online(True)
    info = MapInfo(valid=True, grid_zero=(0.0, 0.0), grid_size=(100000.0, 100000.0),
                   grid_steps=(100000.0, 100000.0))
    img = QImage(512, 512, QImage.Format_RGB32)
    img.fill(QColor("#33475b"))
    mv.load_image(img, new_scene=True, map_info=info)
    mv.set_attitude(Attitude(valid=True, vario=0.0))
    mv.set_telemetry(StateSample(valid=True, altitude_m=500.0, tas_kmh=720.0))
    player = lambda x, y: MapObj(type="aircraft", icon="player", color="yellow", x=x, y=y)
    bomb = lambda x, y: MapObj(type="bombing_point", icon="bombing_point", color="#fa0C00", x=x, y=y)
    mv.set_map_objects([player(0.5, 0.42), bomb(0.5, 0.30)])
    mv.set_map_objects([player(0.5, 0.40), bomb(0.5, 0.30)])
    mv._set_bomb_target_at(mv.mapFromScene(QPointF(0.5 * 512, 0.30 * 512)))
    assert mv._bomb_items and mv._bomb_items[0].time_text(), "倒计时没出来，前置条件不成立"
    mv.set_online(False)
    assert mv._bomb_items[0].time_text() == "", "断线后还挂着投放倒计时"
    # 切显示设置会走 _refresh_bomb_target 重绘: 不能把倒计时/引导线又画回来
    mv._refresh_bomb_target(mv.last_objects())
    assert mv._bomb_items[0].time_text() == "", "断线重绘又把倒计时画回来了"
    assert not mv._bomb_guides, "断线重绘又把引导线画回来了"
    print("test_offline_clears_countdown OK")


def test_non_square_grid_y_scale() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    info = MapInfo(valid=True, grid_zero=(0.0, 0.0), grid_size=(4000.0, 4000.0),
                   grid_steps=(1000.0, 2000.0))
    # 直接喂标定结果: x 每格 125 px、y 每格 250 px。真实比例两轴都是 8 m/px。
    mv._radio_info = info
    mv._fixed_grid.step = (125.0, 250.0)
    scale = mv._metres_per_pixel()
    assert scale is not None
    mx, my = scale
    assert abs(mx - 8.0) < 1e-6, f"x 比例 {mx}"
    assert abs(my - 8.0) < 1e-6, f"y 比例 {my}（旧算法拿 x 的 1000 m 除 y 的 250 px，会算成 4 m/px）"
    print("test_non_square_grid_y_scale OK", (round(mx, 3), round(my, 3)))


def test_bearing_uses_grid_aspect() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    mv = MapView(FakeWin())
    mv.resize(620, 620)
    info = MapInfo(valid=True, grid_zero=(0.0, 0.0), grid_size=(4000.0, 4000.0),
                   grid_steps=(1000.0, 4000.0))
    mv._radio_info = info
    mv._fixed_grid.step = (125.0, 250.0)      # x 8 m/px, y 16 m/px
    mv._img_w = mv._img_h = 512
    player = types.SimpleNamespace(x=0.5, y=0.5)
    # 向东 100 px、向北 100 px: 真实位移 800 m / 1600 m → 方位 26.565°
    bearing = mv._bearing_deg(player, 0.5 + 100 / 512, 0.5 - 100 / 512)
    assert abs(bearing - 26.565) < 0.05, f"方位 {bearing}（旧算法按正方形算会得 45°）"
    print("test_bearing_uses_grid_aspect OK", round(bearing, 3))


if __name__ == "__main__":
    test_reconnect_twice()
    test_reconnect_timeout_keeps_old_thread()
    test_reconnect_after_retired_thread_exited()
    test_fallback_uses_map_extent_not_grid_size()
    test_bogus_map_extent_ignored()
    test_offline_clears_countdown()
    test_non_square_grid_y_scale()
    test_bearing_uses_grid_aspect()
    print("ALL OK")
