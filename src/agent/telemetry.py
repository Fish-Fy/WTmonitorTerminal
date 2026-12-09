"""遥测解析与姿态平滑（纯逻辑，不依赖 Qt，方便单测）。

姿态符号校准示例：
    爬升 Vy = +64.4 m/s  →  aviahorizon_pitch = -6.26°
    俯冲 Vy = -205  m/s  →  aviahorizon_pitch = +50.24°
  ⇒ 这个字段与航空惯例（抬头为正）**相反**，显示前必须取负。
  滚转同理：实测右转弯（罗盘 99°→125°）时 aviahorizon_roll 为负 ⇒ 也要取负。
翻转开关在 config.yaml 的 attitude.invert_pitch / invert_roll —— 若你飞出来觉得方向反了，改配置即可，
不必动代码。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from typing import Any


def _f(d: dict | None, *keys: str) -> float | None:
    """取第一个存在的数值键（战雷键名带单位后缀，逐个试）。"""
    if not isinstance(d, dict):
        return None
    for k in keys:
        v = d.get(k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)) and math.isfinite(v):
            return float(v)
    return None


@dataclass(frozen=True)
class Attitude:
    """/indicators 里的姿态相关量（已按标定翻正符号）。

    pitch/roll 为 None = 这架飞机没给地平仪数据（如 F-15EX 的玻璃座舱），
    由 AttitudeEstimator 用 /state 估算；estimated=True 表示是算出来的，不是仪表值。
    """
    pitch: float | None = None  # 度，抬头为正
    roll: float | None = None   # 度，右倾(右翼下)为正
    heading: float = 0.0        # 度，罗盘 0..360
    vario: float = 0.0          # m/s
    aoa: float | None = None    # 度（indicators 自带的 aoa）
    speed: float | None = None  # indicators 的 speed（与 /state 的空速口径不同，仅作参考）
    vehicle: str = ""           # 机型内部名，如 f_15e
    valid: bool = True
    estimated: bool = False     # 姿态缺失时由 /state 反推


@dataclass(frozen=True)
class StateSample:
    """/state 的关键量（键名带单位后缀，缺失一律 None，绝不猜 0）。"""
    valid: bool = False
    altitude_m: float | None = None
    tas_kmh: float | None = None
    ias_kmh: float | None = None
    mach: float | None = None
    aoa_deg: float | None = None
    aos_deg: float | None = None
    vy_ms: float | None = None
    ny: float | None = None
    roll_rate_degs: float | None = None
    fuel_kg: float | None = None
    fuel0_kg: float | None = None
    throttle_pct: float | None = None
    gear_pct: float | None = None
    flaps_pct: float | None = None


def indicator_vehicle_type(data: dict | None) -> str:
    """Return a specific vehicle ID, independently of the aircraft instruments."""
    if not isinstance(data, dict) or data.get("valid") is not True:
        return ""
    value = data.get("type")
    if not isinstance(value, str):
        return ""
    vehicle = value.strip().rsplit("/", 1)[-1].casefold()
    return "" if vehicle.startswith("dummy_") or vehicle in ("none", "unknown") else vehicle


def parse_indicators(d: dict | None, invert_pitch: bool = True, invert_roll: bool = True) -> Attitude | None:
    """d 为 /indicators 的 JSON dict；整份不可用返回 None。

    没有地平仪的机型（F-15EX 等）只缺 aviahorizon_pitch/roll，罗盘、油量仍在，
    此时返回 pitch/roll=None 的 Attitude，交给 AttitudeEstimator 补姿态。
    """
    if not isinstance(d, dict) or not d.get("valid"):
        return None
    p = _f(d, "aviahorizon_pitch")
    r = _f(d, "aviahorizon_roll")
    h = _f(d, "compass", "compass1") or 0.0
    common = dict(
        heading=h % 360.0,
        vario=_f(d, "vario") or 0.0,
        aoa=_f(d, "aoa"),
        speed=_f(d, "speed"),
        vehicle=str(d.get("type", "") or ""),
        valid=True,
    )
    if p is None or r is None:      # 玻璃座舱/无地平仪: 先保住罗盘与机型
        return Attitude(pitch=None, roll=None, **common)
    return Attitude(
        pitch=(-p if invert_pitch else p),
        roll=(-r if invert_roll else r),
        **common,
    )


def parse_state(d: dict | None) -> StateSample:
    """d 为 /state 的 JSON dict；缺键得 None。"""
    if not isinstance(d, dict):
        return StateSample()
    return StateSample(
        valid=bool(d.get("valid", False)),
        altitude_m=_f(d, "H, m", "AltitudeH", "Altitude"),
        tas_kmh=_f(d, "TAS, km/h", "TAS"),
        ias_kmh=_f(d, "IAS, km/h", "IAS"),
        mach=_f(d, "M", "MNo", "Mach"),
        aoa_deg=_f(d, "AoA, deg", "AoA"),
        aos_deg=_f(d, "AoS, deg", "AoS"),
        vy_ms=_f(d, "Vy, m/s", "Vy"),
        ny=_f(d, "Ny", "GForce"),
        roll_rate_degs=_f(d, "Wx, deg/s"),
        fuel_kg=_f(d, "Mfuel, kg", "Fuel"),
        fuel0_kg=_f(d, "Mfuel0, kg"),
        throttle_pct=_f(d, "throttle 1, %", "throttle 2, %"),
        gear_pct=_f(d, "gear, %"),
        flaps_pct=_f(d, "flaps, %"),
    )


# ------------------------------------------------------------------ 平滑(纯函数)
def approach(cur: float, target: float, dt: float, tau: float) -> float:
    """一阶低通: tau 越小越跟手。target None 时返回 cur。"""
    if target is None:
        return cur
    if tau <= 0 or dt <= 0:
        return float(target)
    a = 1.0 - math.exp(-dt / tau)
    return cur + (float(target) - cur) * a


def approach_angle(cur: float, target: float | None, dt: float, tau: float) -> float | None:
    """按**最短弧**插值角度（罗盘 358°→2° 必须走 0° 近路，不能倒绕 356°）。"""
    if target is None:
        return None
    delta = ((float(target) - cur + 180.0) % 360.0) - 180.0
    return (cur + delta * (1.0 if tau <= 0 or dt <= 0 else 1.0 - math.exp(-dt / tau))) % 360.0


def monotonic() -> float:
    return time.monotonic()


# ---------------------------------------------------------------- 姿态估算(无地平仪机型)
_G = 9.81


class AttitudeEstimator:
    """没有 aviahorizon_pitch/roll 的机型（F-15EX 等）用 /state 反推姿态。

    估算值，不是仪表读数：
      俯仰 = asin(Vy / TAS) + AoA        （航迹角 + 迎角）
      滚转 = atan(V · ω / g)             （协调转弯；ω 为罗盘变化率，取 1.2 s 窗口）
    真实地平仪数据一到就原样放行，不再插值。
    """

    def __init__(self, heading_window: float = 1.2, max_bank: float = 85.0) -> None:
        self.heading_window = float(heading_window)
        self.max_bank = float(max_bank)
        self._hist: list[tuple[float, float]] = []   # (monotonic, heading)

    def reset(self) -> None:
        self._hist.clear()

    def _turn_rate(self, now: float, heading: float) -> float:
        """deg/s，正=右转。窗口内首尾罗盘差 / 时长。"""
        self._hist.append((now, heading))
        cutoff = now - self.heading_window
        while len(self._hist) > 2 and self._hist[0][0] < cutoff:
            self._hist.pop(0)
        if len(self._hist) < 2:
            return 0.0
        t0, h0 = self._hist[0]
        t1, h1 = self._hist[-1]
        dt = t1 - t0
        if dt < 0.15:                       # 采样间距太短，噪声大
            return 0.0
        delta = ((h1 - h0 + 180.0) % 360.0) - 180.0
        return delta / dt

    def update(self, att: Attitude | None, st: StateSample | None, now: float) -> Attitude | None:
        if att is None or not att.valid:
            self.reset()
            return att
        if att.pitch is not None and att.roll is not None:
            self.reset()                    # 这架飞机有真地平仪
            return att
        rate = self._turn_rate(now, att.heading)
        speed_ms = None
        airborne = not (st is not None and st.gear_pct is not None and st.gear_pct >= 95.0)
        if airborne and st is not None and st.valid and st.tas_kmh and st.tas_kmh > 18.0:
            speed_ms = st.tas_kmh / 3.6
        if speed_ms is None:
            return att                      # 地面滑行/没空速: 算不了，保持「无姿态」
        pitch = att.pitch
        if pitch is None and st is not None and st.vy_ms is not None:
            gamma = math.degrees(math.asin(max(-1.0, min(1.0, st.vy_ms / speed_ms))))
            pitch = gamma + (st.aoa_deg or 0.0)
        if pitch is None:
            return att
        roll = att.roll
        if roll is None:
            if abs(rate) < 0.35:
                roll = 0.0                  # 基本平飞，别跟着噪声抖
            else:
                roll = math.degrees(math.atan(speed_ms * math.radians(rate) / _G))
            roll = max(-self.max_bank, min(self.max_bank, roll))
        return replace(att, pitch=pitch, roll=roll, estimated=True)
