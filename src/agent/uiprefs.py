"""界面偏好（右列面板的显示/折叠）读写 data/ui_state.json。

这里只保存界面偏好，绝不写人名/载具/事件内容
（载具识别只在本局内存中保留）。文件缺失、JSON 损坏、
类型错乱都整体回落默认，一个坏文件不许让程序起不来。

战场事件面板默认折叠。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .fitting import DEFAULT_FOLLOW_ZOOM, FOLLOW_ZOOM_RANGE
from .live_maps import MAP_MODES
from .fire_navigation import FirePrefs
from .overlay_position import normalize_overlay_position
from ..i18n import DEFAULT_LANGUAGE, normalize_language

UI_STATE_FILE = "ui_state.json"
log = logging.getLogger(__name__)
COMBAT_OVERLAY_SCALE_MIN = 50
COMBAT_OVERLAY_SCALE_MAX = 200
COMBAT_OVERLAY_SCALE_DEFAULT = 100
WINDOW_LAYOUTS = {"auto": "自动", "landscape": "横屏", "portrait": "竖屏"}
HEATMAP_CONTROLS = {
    "heatmap_opacity": ("热力图透明度", 100),
    "map_base_opacity": ("底图透明度", 100),
    "heatmap_contrast": ("对比度", 200),
    "heatmap_red": ("红色强度", 200),
    "heatmap_blue": ("蓝色强度", 200),
}
HEATMAP_SWITCHES = ("heatmap_live", "heatmap_library")
REPLAY_LAYERS = {"points": "回放点位", "heatmap": "第三方热力图"}

# 面板 key -> 标题(右键「面板」子菜单与折叠标题共用)
LABELS: dict[str, str] = {
    "events": "战场事件（击杀流）",
    "alerts": "威胁告警",
    "schemes": "标点方案",
    "roster": "本局载具识别",
    "maps": "地图（离线规划）",
}

DEFAULTS: dict[str, dict[str, bool]] = {
    "events": {"visible": True, "collapsed": True},      # 折成一行标题, 想看看点数就点开
    # 告警音效面板默认折叠，给识别列表留出空间。
    "alerts": {"visible": True, "collapsed": True},
    "schemes": {"visible": True, "collapsed": False},
    "roster": {"visible": True, "collapsed": False},
    # 地图面板平时藏着: 只有"离线规划"时才顶掉识别面板的位置(见 _set_planning_view)
    "maps": {"visible": False, "collapsed": False},
}


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _number_in_range(value: Any, limits: tuple[float, float], default: float) -> float:
    if type(value) in (int, float) and limits[0] <= value <= limits[1]:
        return float(value)
    return default


def normalize_combat_overlay_scale(value: Any) -> int:
    """校验弹窗缩放百分比；损坏或越界统一回落到 100。"""
    if type(value) is int and COMBAT_OVERLAY_SCALE_MIN <= value <= COMBAT_OVERLAY_SCALE_MAX:
        return value
    return COMBAT_OVERLAY_SCALE_DEFAULT


def _window_rect(value: Any) -> tuple[int, int, int, int] | None:
    if (isinstance(value, list) and len(value) == 4
            and all(type(part) is int and abs(part) < 2**30 for part in value)
            and value[2] > 0 and value[3] > 0):
        return tuple(value)
    return None


@dataclass
class UiPrefs:
    state: dict[str, dict[str, bool]] = field(default_factory=lambda: copy.deepcopy(DEFAULTS))
    alive_only: bool = False          # 载具识别: 隐藏已离场(重生中保持显示); 键名照旧以兼容已有 ui_state.json
    nation_assist: bool = False       # 载具识别: 可选系别辅助; 默认关, 只存偏好(每局锁不落盘)
    # 警戒比例沿用旧键。None = 没动过，跟随 config.yaml。
    guard_radius: float | None = None
    guard_circle: bool = True
    teammate_trails: bool = False
    zone_candidates: bool = False
    fire: FirePrefs = field(default_factory=FirePrefs)
    teammate_deaths: bool = False
    teammate_heading: bool = False
    fixed_crop: bool = True
    follow_player: bool = False        # 跟随玩家偏好，手动查看地图仅在当前对局暂停
    follow_zoom: float = DEFAULT_FOLLOW_ZOOM
    # 叠加显示开关(姿态仪/仪表…): None = 没动过(用 config.yaml→attitude.show), 存的是"开着的项"
    overlay_items: list[str] | None = None
    # 地面载具独立保存叠加层设置。
    overlay_items_ground: list[str] | None = None
    attitude_aircraft_tilt: bool = False  # True: 飞机符号滚转，地平线保持水平
    highlight_killers: bool = False  # 高亮本局击毁过自己的玩家，只持久化开关
    language: str = DEFAULT_LANGUAGE
    rampage_alerts: bool = True
    combat_overlay_rows: bool = True
    nearby_death_popup: bool = True
    chat_translation: bool = False
    online_rating: bool = False      # 联网评分（ThunderSkill），默认关；只存开关，结果不落盘
    tier_arcade: bool = False
    show_ticket_eta: bool = True
    window_layout: str = "auto"
    window_geometry: tuple[int, int, int, int] | None = None
    window_maximized: bool = False
    # None = 没设置过：继续使用 config.yaml 的 combat_overlay.x/y 与旧主屏逻辑。
    combat_overlay_position: dict[str, Any] | None = None
    # 弹窗缩放百分比（整数 50..200），独立于位置保存。
    combat_overlay_scale: int = COMBAT_OVERLAY_SCALE_DEFAULT
    desktop_map_mode: str = "follow"
    phone_map_mode: str = "follow"
    roster_name_width: int = 150
    heatmap_live: bool = False
    heatmap_library: bool = False
    replay_layer: str = "points"
    replay_heatmap_opacity: int | None = None
    heatmap_opacity: int = 55
    map_base_opacity: int = 100
    heatmap_contrast: int = 100
    heatmap_red: int = 100
    heatmap_blue: int = 100
    # 启动时 ui_state.json 存在却读不出来（被占用等）：本次运行不保存，免得用默认值把用户设置覆盖掉。
    read_only: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.combat_overlay_position = normalize_overlay_position(self.combat_overlay_position)
        self.combat_overlay_scale = normalize_combat_overlay_scale(self.combat_overlay_scale)

    @classmethod
    def defaults(cls) -> "UiPrefs":
        return cls(copy.deepcopy(DEFAULTS))

    # ------------------------------------------------------------- 查询
    def visible(self, key: str) -> bool:
        return _bool(self.state.get(key, DEFAULTS.get(key, {})).get("visible"), True)

    def collapsed(self, key: str) -> bool:
        return _bool(self.state.get(key, DEFAULTS.get(key, {})).get("collapsed"),
                     DEFAULTS.get(key, {}).get("collapsed", False))

    def all_hidden(self) -> bool:
        return not any(self.visible(k) for k in LABELS)

    # ------------------------------------------------------------- 修改
    def set(self, key: str, *, visible: bool | None = None, collapsed: bool | None = None) -> None:
        if key not in LABELS:
            return
        slot = self.state.setdefault(key, {"visible": True, "collapsed": False})
        if visible is not None:
            slot["visible"] = bool(visible)
        if collapsed is not None:
            slot["collapsed"] = bool(collapsed)

    def set_alive_only(self, value: bool) -> None:
        self.alive_only = bool(value)

    def set_guard_radius(self, value: float | None) -> None:
        """保存警戒半径占可视区边长的比例。None 恢复 config.yaml 默认。"""
        if value is None:
            self.guard_radius = None
            return
        try:
            self.guard_radius = float(value)
        except (TypeError, ValueError):
            pass                                # 坏输入不进偏好文件

    def set_overlay_items(self, keys) -> None:
        """叠加显示开关持久化(存"开着的项")。空列表 = 全关, 这也是有效状态, 必须存。"""
        try:
            self.overlay_items = [str(k) for k in keys]
        except TypeError:
            pass                                # 坏输入不进偏好文件

    def set_overlay_items_ground(self, keys) -> None:
        """保存地面载具的叠加层设置。"""
        try:
            self.overlay_items_ground = [str(k) for k in keys]
        except TypeError:
            pass

    def set_combat_overlay_position(self, value) -> None:
        """保存战斗提示弹窗位置；None/坏值 = 恢复 config.yaml 默认定位。"""
        self.combat_overlay_position = normalize_overlay_position(value)

    def set_combat_overlay_scale(self, value) -> None:
        """保存战斗提示弹窗大小百分比；损坏或越界回落 100。"""
        self.combat_overlay_scale = normalize_combat_overlay_scale(value)

    # ------------------------------------------------------------- 读写
    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in LABELS:
            out[key] = {"visible": self.visible(key), "collapsed": self.collapsed(key)}
        # _flags 保存界面显示偏好与窗口状态。
        out["_flags"] = {
            "language": self.language,
            "window_layout": self.window_layout,
            "desktop_map_mode": self.desktop_map_mode,
            "phone_map_mode": self.phone_map_mode,
            "replay_layer": self.replay_layer,
            "replay_heatmap_opacity": self.replay_heatmap_opacity,
            "roster_name_width": self.roster_name_width,
            "alive_only": bool(self.alive_only),
            "nation_assist": bool(self.nation_assist),
            "attitude_aircraft_tilt": bool(self.attitude_aircraft_tilt),
            "highlight_killers": bool(self.highlight_killers),
            "rampage_alerts": self.rampage_alerts,
            "combat_overlay_rows": self.combat_overlay_rows,
            "nearby_death_popup": self.nearby_death_popup,
            "chat_translation": self.chat_translation,
            "online_rating": bool(self.online_rating),
            "tier_arcade": bool(self.tier_arcade),
            "show_ticket_eta": self.show_ticket_eta,
            "guard_radius": self.guard_radius,
            "guard_circle": self.guard_circle,
            "teammate_trails": self.teammate_trails,
            "zone_candidates": self.zone_candidates,
            "fire": self.fire.dump(),
            "teammate_deaths": self.teammate_deaths,
            "teammate_heading": self.teammate_heading,
            "fixed_crop": self.fixed_crop,
            "follow_player": bool(self.follow_player),
            "follow_zoom": self.follow_zoom,
            "overlay_items": (None if self.overlay_items is None else list(self.overlay_items)),
            "overlay_items_ground": (None if self.overlay_items_ground is None
                                     else list(self.overlay_items_ground)),
        }
        if self.window_geometry is not None:
            out["_flags"]["window_geometry"] = list(self.window_geometry)
            out["_flags"]["window_maximized"] = self.window_maximized
        overlay_position = normalize_overlay_position(self.combat_overlay_position)
        if overlay_position is not None:
            out["_flags"]["combat_overlay_position"] = dict(overlay_position)
        out["_flags"]["combat_overlay_scale"] = normalize_combat_overlay_scale(
            self.combat_overlay_scale)
        for key in (*HEATMAP_SWITCHES, *HEATMAP_CONTROLS):
            out["_flags"][key] = getattr(self, key)
        return out

    @classmethod
    def from_dict(cls, raw: Any) -> "UiPrefs":
        p = cls.defaults()
        if not isinstance(raw, dict):
            return p
        flags = raw.get("_flags")
        if isinstance(flags, dict):
            layer = flags.get("replay_layer")
            if layer == "both":  # Migrate the retired overlay to heatmap analysis.
                layer = "heatmap"
            if isinstance(layer, str) and layer in REPLAY_LAYERS:
                p.replay_layer = layer
            opacity = flags.get("replay_heatmap_opacity")
            if type(opacity) is int and 1 <= opacity <= 100:
                p.replay_heatmap_opacity = opacity
            for key in HEATMAP_SWITCHES:
                setattr(p, key, _bool(flags.get(key), getattr(p, key)))
            for key, (_, maximum) in HEATMAP_CONTROLS.items():
                value = flags.get(key)
                if type(value) is int and 0 <= value <= maximum:
                    setattr(p, key, value)
            name_width = flags.get("roster_name_width")
            if type(name_width) is int and 24 <= name_width <= 4096:
                p.roster_name_width = name_width
            p.language = normalize_language(flags.get("language", DEFAULT_LANGUAGE))
            layout = flags.get("window_layout")
            if isinstance(layout, str) and layout in WINDOW_LAYOUTS:
                p.window_layout = layout
            p.window_geometry = _window_rect(flags.get("window_geometry"))
            if p.window_geometry is not None:
                p.window_maximized = _bool(flags.get("window_maximized"), False)
            for key in ("desktop_map_mode", "phone_map_mode"):
                mode = flags.get(key)
                if isinstance(mode, str) and mode in MAP_MODES:
                    setattr(p, key, mode)
            p.alive_only = _bool(flags.get("alive_only"), p.alive_only)
            p.nation_assist = _bool(flags.get("nation_assist"), p.nation_assist)
            p.attitude_aircraft_tilt = _bool(flags.get("attitude_aircraft_tilt"), False)
            p.highlight_killers = _bool(flags.get("highlight_killers"), False)
            p.rampage_alerts = _bool(flags.get("rampage_alerts"), p.rampage_alerts)
            p.combat_overlay_rows = _bool(flags.get("combat_overlay_rows"), p.combat_overlay_rows)
            p.nearby_death_popup = _bool(flags.get("nearby_death_popup"), p.nearby_death_popup)
            p.chat_translation = _bool(flags.get("chat_translation"), p.chat_translation)
            p.online_rating = _bool(flags.get("online_rating"), p.online_rating)
            p.tier_arcade = _bool(flags.get("tier_arcade"), p.tier_arcade)
            p.show_ticket_eta = _bool(flags.get("show_ticket_eta"), p.show_ticket_eta)
            p.guard_circle = _bool(flags.get("guard_circle"), p.guard_circle)
            p.teammate_trails = _bool(flags.get("teammate_trails"), p.teammate_trails)
            p.zone_candidates = _bool(flags.get("zone_candidates"), p.zone_candidates)
            p.fire = FirePrefs.load(flags.get("fire"))
            p.teammate_deaths = _bool(flags.get("teammate_deaths"), p.teammate_deaths)
            p.teammate_heading = _bool(flags.get("teammate_heading"), p.teammate_heading)
            p.follow_player = _bool(flags.get("follow_player"), p.follow_player)
            # 旧配置只保存了跟随时，保留该选择，避免默认裁切抢占视角。
            p.fixed_crop = _bool(flags.get("fixed_crop"), p.fixed_crop and not p.follow_player)
            p.follow_zoom = _number_in_range(flags.get("follow_zoom"), FOLLOW_ZOOM_RANGE, p.follow_zoom)
            gr = flags.get("guard_radius")
            if isinstance(gr, (int, float)) and not isinstance(gr, bool):
                p.guard_radius = float(gr)
            oi = flags.get("overlay_items")
            if isinstance(oi, list):                # 类型不对就当没存过, 回落默认
                p.overlay_items = [str(x) for x in oi]
            og = flags.get("overlay_items_ground")
            if isinstance(og, list):
                p.overlay_items_ground = [str(x) for x in og]
            p.combat_overlay_position = normalize_overlay_position(
                flags.get("combat_overlay_position"))
            p.combat_overlay_scale = normalize_combat_overlay_scale(
                flags.get("combat_overlay_scale", COMBAT_OVERLAY_SCALE_DEFAULT))
        for key in LABELS:
            st = raw.get(key)
            if not isinstance(st, dict):
                continue                          # 缺键/类型错 => 该项保持默认
            dft = DEFAULTS[key]
            p.state[key] = {"visible": _bool(st.get("visible"), dft["visible"]),
                            "collapsed": _bool(st.get("collapsed"), dft["collapsed"])}
        return p

    def save(self, data_root: Path | str) -> Path | None:
        """存不下偏好不影响功能：失败返回 None 并记警告。"""
        if self.read_only:
            log.warning("启动时未能读取 %s，本次运行不保存界面设置，以免覆盖原有设置", UI_STATE_FILE)
            return None
        temporary = None
        try:
            p = Path(data_root) / UI_STATE_FILE
            p.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                             prefix=".ui-state-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(self.to_dict(), stream, ensure_ascii=False, indent=2)
            os.replace(temporary, p)
            return p
        except Exception as error:
            log.warning("界面设置保存失败：%s", error)
            return None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    @classmethod
    def load(cls, data_root: Path | str) -> "UiPrefs":
        """文件不存在 ⇒ 默认值；暂时读不出 ⇒ 默认值且本次不保存；内容损坏 ⇒ 先备份再用默认值。

        以前一律静默回落默认，下一次改任何设置就用默认值覆盖原文件（语言、窗口、热力图参数全丢）。
        """
        path = Path(data_root) / UI_STATE_FILE
        try:
            payload = path.read_bytes()
        except FileNotFoundError:
            return cls.defaults()
        except OSError as error:
            log.warning("无法读取 %s（%s），本次使用默认界面设置且不保存", UI_STATE_FILE, error)
            prefs = cls.defaults()
            prefs.read_only = True
            return prefs
        try:
            raw = json.loads(payload.decode("utf-8-sig"))
            if not isinstance(raw, dict):
                # 合法 JSON 但根不是对象（列表、字符串、null）：按损坏处理，先备份再用默认值，
                # 否则默认值会在下次保存时直接覆盖掉原文件。
                raise ValueError(f"根节点应为对象，实际是 {type(raw).__name__}")
            return cls.from_dict(raw)
        except (UnicodeDecodeError, ValueError) as error:
            backup = path.with_name(f"{UI_STATE_FILE}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
            try:
                os.replace(path, backup)
            except OSError as move_error:
                log.warning("%s 已损坏（%s）且无法备份（%s），本次不保存界面设置", UI_STATE_FILE, error, move_error)
                prefs = cls.defaults()
                prefs.read_only = True
                return prefs
            log.warning("%s 已损坏（%s），已备份为 %s，界面设置恢复默认", UI_STATE_FILE, error, backup.name)
            return cls.defaults()
