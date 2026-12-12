"""解析 /map_info.json -> 地图地理边界, 用于像素↔世界坐标校准。

字段示例(实测):
{
  "grid_size" : [1850.0, 1700.0],   # 有效战场尺寸(米)
  "grid_steps": [250.0, 250.0],     # 网格步长
  "grid_zero" : [-462.0, 978.0],    # 战场左上角的世界坐标
  "map_min"   : [-2048.0, -2048.0], # 世界绝对边界
  "map_max"   : [2048.0, 2048.0],
  "hud_type"  : 1,
  "map_generation": 2,
  "valid"     : true
}
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


def _bad(key: str, value) -> None:
    # 同一字段同一坏值会每轮出现；diagnostics 的防刷屏过滤保证一分钟只记 3 次。
    log.warning("map_info.json 字段 %s 的值 %r 无效，已使用默认值", key, value)


def _finite_pair(value) -> tuple[float, float] | None:
    """只接受真正的二元数值数组；字符串、布尔、伪数组一律当坏值。"""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        return None
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, OverflowError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


def _pair(d: dict, key: str, default: tuple[float, float]) -> tuple[float, float]:
    value = d.get(key)
    if value is None:
        return default
    pair = _finite_pair(value)
    if pair is not None:
        return pair
    _bad(key, value)
    return default


def _int(d: dict, key: str, default: int) -> int:
    value = d.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        _bad(key, value)
        return default
    try:
        number = float(value)
        if math.isfinite(number) and number == int(number):
            return int(number)
    except (TypeError, ValueError, OverflowError):
        pass
    _bad(key, value)
    return default


def _flag(d: dict, key: str) -> bool:
    value = d.get(key, False)
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    _bad(key, value)
    return False


@dataclass
class MapInfo:
    valid: bool = False
    grid_zero: tuple[float, float] = (0.0, 0.0)    # 世界坐标
    grid_size: tuple[float, float] = (0.0, 0.0)    # 米
    grid_steps: tuple[float, float] = (250.0, 250.0)
    map_min: tuple[float, float] = (-2048.0, -2048.0)
    map_max: tuple[float, float] = (2048.0, 2048.0)
    hud_type: int = 0
    map_generation: int = 0
    # 解析时缺失的原点与真实零原点必须区分，直接构造的对象沿用默认原点。
    _has_origin: bool = field(default=True, repr=False)

    @property
    def scene_geometry_available(self) -> bool:
        """场景关键几何（grid_zero / grid_size）是否可用于场景名、换图和入库。

        与 valid 相互独立：valid 仍表示是否在对局里；几何损坏时只是不能据此换图，
        不能拿 (0, 0) 之类的默认值去生成伪场景名。
        """
        size = _finite_pair(self.grid_size)
        return (self._has_origin and _finite_pair(self.grid_zero) is not None
                and size is not None and min(size) > 0)

    @classmethod
    def from_dict(cls, d: dict) -> "MapInfo":
        """逐字段容错：单个字段缺失或损坏只让该字段回到默认值（并记警告），
        不再让整个解析抛错——否则换图判断整轮跳过，地图会一直卡在上一张。"""
        if not isinstance(d, dict):
            log.warning("map_info.json 不是 JSON 对象（%s），按无效地图处理", type(d).__name__)
            return cls()
        dft = cls()
        valid = _flag(d, "valid")
        origin = _finite_pair(d.get("grid_zero"))
        size = _finite_pair(d.get("grid_size"))
        if valid and origin is None:
            _bad("grid_zero", d.get("grid_zero"))
        if valid and (size is None or min(size) <= 0):
            _bad("grid_size", d.get("grid_size"))
        return cls(
            valid=valid,
            grid_zero=origin or dft.grid_zero,
            grid_size=size or dft.grid_size,
            _has_origin=origin is not None,
            grid_steps=_pair(d, "grid_steps", (0.0, 0.0)),
            map_min=_pair(d, "map_min", (0.0, 0.0)),
            map_max=_pair(d, "map_max", (0.0, 0.0)),
            hud_type=_int(d, "hud_type", dft.hud_type),
            map_generation=_int(d, "map_generation", dft.map_generation),
        )
