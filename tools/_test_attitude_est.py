"""离线自测: 无地平仪机型(F-15EX)的姿态估算 + 姿态仪 None 安全（不需要游戏）。"""
from __future__ import annotations

import math
import os
import sys

# 无显示服务器的 CI 上也能跑: 必须在建 QApplication 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from src.agent.telemetry import Attitude, AttitudeEstimator, StateSample, parse_indicators


def close(a: float, b: float, tol: float = 0.15) -> bool:
    return abs(a - b) <= tol


def test_f15ex_keeps_compass() -> None:
    """F-15EX: 没有 aviahorizon_*，但罗盘/机型要保住（不能整份丢弃）。"""
    d = {
        "valid": True, "type": "f_15ex", "army": "air",
        "compass": 97.809677, "fuel": 1908.9, "gears": 0, "throttle": 1.1,
        "stick_elevator": -0.0718, "stick_ailerons": -0.0002,
    }
    att = parse_indicators(d)
    assert att is not None, "F-15EX 不该整份返回 None"
    assert att.pitch is None and att.roll is None, (att.pitch, att.roll)
    assert close(att.heading, 97.81), att.heading
    assert att.vehicle == "f_15ex", att.vehicle
    assert att.estimated is False
    print("test_f15ex_keeps_compass OK  heading=%.2f vehicle=%s" % (att.heading, att.vehicle))


def test_pitch_from_state() -> None:
    """pitch = asin(Vy/TAS) + AoA：1108 km/h、Vy 84.3、AoA -0.9 → ≈15.0°。"""
    att = Attitude(pitch=None, roll=None, heading=97.8, vehicle="f_15ex")
    st = StateSample(valid=True, tas_kmh=1108.0, vy_ms=84.3, aoa_deg=-0.9)
    est = AttitudeEstimator()
    out = est.update(att, st, 100.0)
    assert out is not None and out.pitch is not None and out.roll is not None
    assert out.estimated is True
    assert close(out.pitch, 15.0, 0.25), out.pitch
    assert close(out.roll, 0.0, 0.01), out.roll
    print("test_pitch_from_state OK  pitch=%.2f roll=%.2f" % (out.pitch, out.roll))


def test_bank_from_heading_rate() -> None:
    """协调转弯: 300 km/h 下 4°/s 右转 → atan(V·ω/g) ≈ 30.6°。"""
    est = AttitudeEstimator()
    st = StateSample(valid=True, tas_kmh=300.0, vy_ms=0.0, aoa_deg=0.0)
    est.update(Attitude(pitch=None, roll=None, heading=90.0), st, 200.0)
    out = est.update(Attitude(pitch=None, roll=None, heading=92.0), st, 200.5)
    assert out is not None and out.roll is not None
    v = 300.0 / 3.6
    want = math.degrees(math.atan(v * math.radians(2.0 / 0.5) / 9.81))
    assert close(out.roll, want, 0.2), (out.roll, want)
    print("test_bank_from_heading_rate OK  roll=%.2f want=%.2f" % (out.roll, want))


def test_ground_gear_down_no_estimate() -> None:
    """起落架放到底(地面滑行/起飞滑跑)：速度再大也不估算，避免轮子转向被当成滚转。"""
    st = StateSample(valid=True, tas_kmh=180.0, vy_ms=0.0, aoa_deg=0.0, gear_pct=100.0)
    est = AttitudeEstimator()
    est.update(Attitude(pitch=None, roll=None, heading=0.0), st, 1.0)
    out = est.update(Attitude(pitch=None, roll=None, heading=3.0), st, 1.5)
    assert out is not None and out.pitch is None and out.estimated is False
    print("test_ground_gear_down_no_estimate OK")


def test_real_horizon_passthrough() -> None:
    """有真地平仪：原样放行，estimated 保持 False。"""
    att = Attitude(pitch=5.0, roll=-10.0, heading=45.0)
    out = AttitudeEstimator().update(att, StateSample(valid=True, tas_kmh=500.0), 1.0)
    assert out is att and out.estimated is False and out.pitch == 5.0
    print("test_real_horizon_passthrough OK")


def test_no_speed_keeps_no_attitude() -> None:
    """地面/无空速：估不出来就保持 None，交给姿态仪显示「无信号」，不许瞎给 0。"""
    out = AttitudeEstimator().update(
        Attitude(pitch=None, roll=None, heading=0.0), StateSample(valid=True, tas_kmh=3.0), 1.0)
    assert out is not None and out.pitch is None and out.estimated is False
    print("test_no_speed_keeps_no_attitude OK")


def test_overlay_none_safe() -> None:
    """姿态为 None 时 tick 不崩，面板照样画（显示无信号）。"""
    from src.ui.overlay import MapOverlay
    from src.config import Config
    app = QApplication.instance() or QApplication([])
    ov = MapOverlay(Config())
    ov.set_attitude(Attitude(pitch=None, roll=None, heading=90.0, vehicle="f_15ex"))
    ov.tick()
    assert ov.stale is True
    img = ov.grab().toImage()
    assert img.width() > 0 and img.height() > 0
    print("test_overlay_none_safe OK  %dx%d stale=%s" % (img.width(), img.height(), ov.stale))


if __name__ == "__main__":
    test_f15ex_keeps_compass()
    test_pitch_from_state()
    test_bank_from_heading_rate()
    test_real_horizon_passthrough()
    test_ground_gear_down_no_estimate()
    test_no_speed_keeps_no_attitude()
    test_overlay_none_safe()
    print("ALL OK")
