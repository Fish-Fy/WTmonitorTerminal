"""地图视图: 底图 + 地图对象(玩家/敌友/出生点/占领区) + 轨迹/击杀/死亡标记 + 自定义标点。

坐标系: 归一化 [0,1] 直接与 /map.img 像素对齐(像素 = 坐标 * 图像尺寸)。
右键编辑战术标点、连线和区域；Shift+左键快速加点或连接节点。

敌方红色单位(有意保留, 勿当外挂删掉): /map_obj.json 只在目标被我方侦察点亮后才下发它,
即游戏内小地图本来就能看到这个点; 这里只是把已有信息重绘到大尺寸底图上, 不产生额外视野。

阵营与名字为什么接不起来(实测穷尽 8111 的全部端点): /map_obj.json **有阵营但无名字**
(color 蓝/红/黄 + 机型类别), /hudmsg **有名字与机型但无阵营**(mode/sender 恒空、enemy 恒 false),
/gamechat 实测返回空数组, 端点全集里没有 /players 之类的名册接口。
⇒ 无法直接读出"某玩家是哪一阵营", 只能靠击杀文案构成的交战图反推(见 src/agent/roster.py)。
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from functools import cache
from itertools import chain
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QLineF, QSignalBlocker, Qt, Signal, QRect, QRectF, QPointF, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QFont, QFontDatabase, QImage, QPen, QPixmap, QAction, QKeySequence, QPainter, QPolygonF, QPainterPath,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsScene, QGraphicsView, QGraphicsPixmapItem, QGraphicsItem,
    QGraphicsPolygonItem, QGraphicsLineItem, QGraphicsRectItem,
    QGraphicsEllipseItem, QGraphicsPathItem, QGraphicsSimpleTextItem, QInputDialog, QMessageBox,
    QStyle, QStyleOptionGraphicsItem, QRubberBand, QGraphicsItemGroup, QComboBox, QLabel, QPushButton, QDialog, QCheckBox,
    QApplication,
)

from ..i18n import tr
from ..store import scheme_edit
from ..store.models import Marker, PathLink, Scheme, MARKER_TYPES, MARKER_TYPE_CHOICES, HIDDEN_TYPES
from ..store.areas import AREA_SHAPES, AREA_TYPES, MAX_AREAS, Area
from ..agent.mapobj import MapObj, TEAM_COLORS, spawn_type
from ..agent.live_maps import fixed_map_frame, map_geometry, task_crop_bounds
from ..agent.threatwatch import RADIUS_MAX, RADIUS_MIN   # 判定与绘制共用同一个半径下限
from ..agent.fitting import DEFAULT_FOLLOW_ZOOM, FOLLOW_ZOOM_RANGE
from ..agent import shapes
from ..agent.teammate_tracks import (
    Observation, Position, TeammateDeathMatcher, TeammateIconLossTracker, match_teammates,
)
from ..agent.hudmsg import HudEvent
from ..agent.telemetry import Attitude, StateSample
from .overlay import ITEM_LABELS, MapOverlay
from .adaptive_map import AdaptiveView
from .settings import DisplaySettings
from ..agent.zone_candidates import ZoneCandidates
from ..agent.zone_respawn import (
    ZONE_KINDS, ZoneRespawnTracker, countdown_text,
)
from .air_target_icons import (
    make_zone_candidate, make_zone_ghost, place_ghost_label, make_runway, RUNWAY_HIT_PX,
    ground_symbol_kind, make_heading_ring, make_spawn_item, make_target_item, target_kind,
)
from .fire_control_marker import FireControlMarker, is_fire_control
from .fire_navigation import FireController
from .bomb_target_marker import BombTargetMarker
from ..agent.fire_control_guidance import approach_waypoint, course_aligned, nearest_runway, runway_approach
from .area_editor import AreaEditor
from .sector_editor import SectorEditor
from .area_items import AreaBoundaryOverlay, AreaItem, spawn_area_items
from .sniper_targets import layout_fan
from ..store.sniper_sectors import linked_sectors, relocate
from .scheme_path_item import SchemePathItem, visible_link_pairs
from .submenu_aim import AimMenu
from .radio_overlay import paint_radio_alerts


if TYPE_CHECKING:
    from .main_window import MainWindow

AREA_DRAW_MODES = (
    ("circle", "圆形（拖拽）"),
    ("circle_three_points", "圆形（三点定圆）"),
    ("polygon", AREA_SHAPES["polygon"]),
)

# 视口横幅: 游戏没下发地图对象时, 把原因写在**地图上**而不是只写状态栏
# 部署和等待重生时，`/map_obj.json` 可能返回空响应。
BANNER_STALE = "非实时 · 缓存画面"
BANNER_EMPTY = "等待实时数据"
ANNOTATION_OUTLINE_PX = 10.0
ANNOTATION_FADE_PX = 42.0
# 出生点剪影靠近淡化：本人图标进入外圈开始变淡，进入内圈降到下限（不完全消失，仍能认出出生点）。
SPAWN_FADE_INNER_PX = 14.0
SPAWN_FADE_OUTER_PX = 60.0
SPAWN_FADE_MIN = 0.18
PLAYER_LAYER = 42.0
TEAMMATE_TRAIL_SECONDS = 45.0
GROUND_BATTLE_AIRCRAFT_TRAIL_SECONDS = 10.0
TEAMMATE_FRAME_GAP_SECONDS = 2.0
TEAMMATE_DEATH_SECONDS = 9 * 60
NEARBY_DEATH_SECONDS = 90
TEAMMATE_DEATH_RADIUS = 0.025  # 归一化地图距离，和当前视角无关
SCHEME_LINK_HIT_RADIUS_PX = 12
# 点选轰炸目标时，落点离地图轰炸点(bombing_point)这么近就吸附过去
BOMB_POINT_SNAP_PX = 18.0
GRAVITY_MS2 = 9.81
RUNWAY_GUIDE_COLOR = "#63e4ef"
FALL_TIME_CAP_S = 999.0

# 对象 type -> (显示名, 形状: tri/diamond/spawn/segment)
OBJ_TYPES: dict[str, tuple[str, str]] = {
    "airfield":             ("机场",     "segment"),
    "capture_zone":         ("占领区",   "segment"),
    "respawn_base_tank":    ("坦出生点", "spawn"),
    "respawn_base_fighter": ("战斗机出生点", "spawn"),
    "respawn_base_bomber":  ("轰炸机出生点", "spawn"),
    "respawn_base_ship":    ("舰船出生点", "spawn"),
    "respawn_base_boat":    ("舰船出生点", "spawn"),
    "respawn_base_ucav":    ("无人机出生", "spawn"),
    "ground_model":         ("地面单位", "diamond"),
    "bombing_point":        ("轰炸战区", "target"),
    "defending_point":      ("防守战区", "shield"),
    "aircraft":             ("空中单位", "tri"),
}


def _annotation_opacity(distance: float, inner: float, outer: float) -> float:
    if distance >= outer:
        return 1.0
    if distance <= inner:
        return 0.0
    fraction = (distance - inner) / (outer - inner)
    return round(fraction * fraction * (3 - 2 * fraction), 2)


class MarkerItem(QGraphicsPixmapItem):
    """单个标点图元。

    拖动结束后保存标点坐标，并重画相关连线。
    """

    def __init__(self, marker: Marker, view: "MapView"):
        pm = view.make_marker_pixmap(marker.type)
        super().__init__(pm)
        self.marker = marker
        self._view = view
        self._fill_opacity = 1.0
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setZValue(45.0)
        self.setAcceptHoverEvents(marker.id in view._sniper_sites)
        self.setToolTip(self._tip())

    def hoverEnterEvent(self, event):
        self._view._hover_site = self.marker.id
        self._view.refresh_sniper_focus()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        if self._view._hover_site == self.marker.id:
            self._view._hover_site = None
            self._view.refresh_sniper_focus()
        super().hoverLeaveEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged and value:
            self._view.start_selection_blink()
        return super().itemChange(change, value)

    def set_fill_opacity(self, opacity):
        if opacity != self._fill_opacity:
            self._fill_opacity = opacity
            self.update()

    def paint(self, painter, option, widget=None):
        selected = self.isSelected()
        if not selected and self._fill_opacity == 1.0:
            super().paint(painter, option, widget)
            return
        painter.save()
        if selected:
            option = QStyleOptionGraphicsItem(option)
            option.state &= ~QStyle.StateFlag.State_Selected
            if self._view._selection_dim and self._view._focused_site != self.marker.id:
                painter.setOpacity(painter.opacity() * .28)
        opacity = painter.opacity()
        if self._fill_opacity > 0.0:
            painter.setOpacity(opacity * self._fill_opacity)
            super().paint(painter, option, widget)
        if self._fill_opacity < 1.0:
            painter.setOpacity(opacity)
            painter.drawPixmap(self.offset(), self._view.make_marker_pixmap(self.marker.type, outline=True))
        painter.restore()

    # ---- 拖动后的坐标回写(由 MapView.mouseReleaseEvent 统一触发) ----
    def sync_marker_pos(self) -> bool:
        """把图元当前位置写回归一化坐标; 有变化返回 True。

        PySide6 下 `QGraphicsItem.itemChange` 可能不发出
        `ItemPositionHasChanged`: 拖完 `marker.cx/cy` 一直没变, 连线也就永远定死在创建时的
        端点上。改为在 `MapView.mouseReleaseEvent`(松手必然触发)里统一扫描回写。
        """
        v = self._view
        c = self.sceneBoundingRect().center()     # 含图元 scale, 取真实几何中心
        cx = max(0.0, min(1.0, c.x() / max(v._img_w, 1.0)))
        cy = max(0.0, min(1.0, c.y() / max(v._img_h, 1.0)))
        if abs(self.marker.cx - cx) < 1e-9 and abs(self.marker.cy - cy) < 1e-9:
            return False              # _relayout_markers 也会走到这, 值没变就别白重画一遍
        self.marker.cx, self.marker.cy = cx, cy
        self.setToolTip(self._tip())
        return True

    def _tip(self) -> str:
        tname, _, _ = MARKER_TYPES.get(self.marker.type, (tr("自定义"), "#888", "dot"))
        lbl = f"{self.marker.label} " if self.marker.label else ""
        note = f"\n{self.marker.note}" if self.marker.note else ""
        if self.marker.id in self._view._sniper_sites:
            note += "\n" + tr("扇形表示历史主要射向 · 单击展开，点空白恢复")
        return f"[{tr(tname)}] {lbl}({self.marker.cx:.3f},{self.marker.cy:.3f}){note}"


@dataclass(slots=True)
class TrackPoint:
    position: Position
    expires_at: float | None
    segment: bool = False  # 是否连接到前一个采样点


class TrackState:
    """玩家的轨迹状态。"""
    __slots__ = ("points", "dead")

    def __init__(self):
        self.points: deque[TrackPoint] = deque()
        self.dead: bool = False


@dataclass(slots=True)
class TeammateDeath:
    position: Position
    expires_at: float


def _nearby_death_groups(deaths: list[TeammateDeath]) -> list[list[Position]]:
    """把由相邻阵亡点连起来的标记画在一起。"""
    remaining = [death.position for death in deaths]
    groups = []
    while remaining:
        group = [remaining.pop()]
        for point in group:
            distant = []
            for other in remaining:
                if math.dist(point, other) <= TEAMMATE_DEATH_RADIUS:
                    group.append(other)
                else:
                    distant.append(other)
            remaining = distant
        groups.append(group)
    return groups


@cache
def _map_label_font() -> QFont:
    font_path = Path(__file__).resolve().parents[2] / "assets/fonts/rajdhani/Rajdhani-Bold.ttf"
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
    font = QFont(families[0] if families else "Arial")
    font.setPixelSize(16)
    font.setBold(True)
    return font


class FixedMapGrid(QGraphicsRectItem):
    """World-aligned grid with partial edge cells and a metric scale bar.

    Fixed crop keeps the unshifted calibrated frame as the lattice origin and
    clips drawing to the active crop rectangle; edge panning moves the crop,
    never the grid. Follow mode keeps the same frame and origin but clips to the
    current viewport intersection instead.
    """

    def __init__(self, view=None):
        super().__init__()
        self._view = view
        self.follow = False
        self.step = (0.0, 0.0)
        self.origin = QPointF()
        self.metres = 0.0
        self.playable = None
        self._panned_crop = None

    def set_crop_view(self, area):
        """Track the active panned crop; the calibrated frame stays untouched."""
        if area is not None:
            area = QRectF(area)
            if not area.isValid() or area.isEmpty() or area == self.rect():
                area = None
        current = getattr(self, "_panned_crop", None)
        if area == current:
            return
        self.prepareGeometryChange()
        self._panned_crop = QRectF(area) if area is not None else None
        self.update()

    def boundingRect(self):
        rect = super().boundingRect()
        panned = getattr(self, "_panned_crop", None)
        return rect.united(panned) if panned is not None else rect

    def configure(self, area, frame, info, image_width, image_height, *, follow=False):
        self.setRect(area)
        x, y, width, height = map_geometry(info)
        self.step = (info.grid_steps[0] / width * image_width,
                     info.grid_steps[1] / height * image_height)
        self.origin = QPointF((info.grid_zero[0] - x) / width * image_width + frame.first_column * self.step[0],
                              (y - info.grid_zero[1]) / height * image_height + frame.first_row * self.step[1])
        self.metres = info.grid_steps[0]
        self.playable = None
        if frame.playable is not None:
            left, top, right, bottom = frame.playable
            self.playable = QRectF(left * image_width, top * image_height,
                                   (right - left) * image_width, (bottom - top) * image_height)
        self.follow = bool(follow)

    def visible_rect(self):
        """Visible part of the calibrated frame; the frame itself stays fixed.

        Fixed crop keeps drawing the world grid inside the unshifted calibrated
        frame, intersected with the active crop when edge panning reveals more
        terrain. Follow clips to the current viewport intersection instead.
        """
        area = self.rect()
        view = self._view
        if view is None:
            return area
        try:
            if getattr(view, "fixed_crop", False):
                active = view.sceneRect()
                if active.isValid() and not active.isEmpty():
                    return area.intersected(active)
                return area
            if not self.follow:
                return area
            visible = view.mapToScene(view.viewport().rect()).boundingRect()
        except (AttributeError, RuntimeError):
            return area
        return visible.intersected(area)

    def cells(self, axis, area=None):
        area = self.rect() if area is None else area
        start, end = (area.left(), area.right()) if axis == 0 else (area.top(), area.bottom())
        origin = self.origin.x() if axis == 0 else self.origin.y()
        step = self.step[axis]
        return [(index, origin + index * step, origin + (index + .5) * step)
                for index in range(math.floor((start - origin) / step), math.ceil((end - origin) / step))]

    def scale_bar_span(self, area=None):
        area = self.rect() if area is None else area
        column, _ = self.step
        origin = self.origin.x()
        last_line = origin + math.floor((area.right() - origin) / column + 1e-9) * column
        if last_line - column >= area.left() - column * 1e-9:
            return last_line - column, last_line
        width = min(column, area.width() * .4)
        right = area.right() - min(.12 * column, .1 * area.width())
        return right - width, right

    def _scale_label(self, metres: float) -> str:
        if self._view is not None and self._view._aircraft_active:
            return f"{metres / 1000:g} km"
        return f"{metres:g} m"

    def paint_red_zone(self, painter, red_area, allowed):
        # Stripes stay phase-locked to the full calibrated frame, so panning
        # extends them smoothly instead of shifting or re-tinting old pixels.
        frame = self.rect()
        red_zone = QPainterPath()
        red_zone.addRect(red_area)
        excluded = red_area.intersected(allowed)
        if not excluded.isEmpty():
            red_zone.addRect(excluded)
        red_zone.setFillRule(Qt.FillRule.OddEvenFill)
        painter.save()
        painter.setClipPath(red_zone, Qt.ClipOperation.IntersectClip)
        painter.fillRect(red_area, QColor(154, 56, 34, 26))
        _, row = self.step
        painter.setPen(QPen(QColor(186, 88, 38, 91), row * .047))
        pitch = row * .145
        phase = frame.left() - frame.bottom()
        draw_area = frame.united(red_area)
        first = math.floor((draw_area.left() - draw_area.bottom() - phase) / pitch)
        last = math.ceil((draw_area.right() - draw_area.top() - phase) / pitch)
        for i in range(first, last + 1):
            offset = phase + i * pitch
            painter.drawLine(QPointF(draw_area.top() + offset, draw_area.top()),
                             QPointF(draw_area.bottom() + offset, draw_area.bottom()))
        painter.restore()

    def paint(self, painter, option, widget=None):
        area = self.rect()
        column, row = self.step
        if column <= 0 or row <= 0:
            return
        # QGraphicsScene.render 导出完整底图时没有视口，网格不受电脑平移、裁切影响。
        clip = self.visible_rect() if widget is not None else area
        red_area = self._panned_crop if widget is not None and self._panned_crop is not None else clip
        allowed = self.playable if self.playable is not None else area
        if (self.playable is not None or self._panned_crop is not None) and not red_area.isEmpty():
            self.paint_red_zone(painter, red_area, allowed)
        if clip.isEmpty():
            return
        follow = self.follow and widget is not None
        zoom = max(float(getattr(self._view, "_zoom", 1.0) or 1.0), 1e-6) if follow else 1.0
        painter.save()
        painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
        pen = QPen(QColor(11, 16, 23, 142), 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(area)
        for _, x, _ in self.cells(0, clip):
            painter.drawLine(QPointF(x, clip.top()), QPointF(x, clip.bottom()))
        for _, y, _ in self.cells(1, clip):
            painter.drawLine(QPointF(clip.left(), y), QPointF(clip.right(), y))

        font = QFont(_map_label_font())
        if follow:
            # Follow zoom spans 1..10; keep labels readable in screen pixels
            # instead of scaling them with the cell's scene size.
            font_px = max(10.0, min(16.0, min(column, row) * zoom * .20))
            font.setPixelSize(max(1, round(font_px / zoom)))
            top_pad = left_pad = (font_px * .55 + 3.0) / zoom
            bottom_pad = (font_px * 1.5 + 4.0) / zoom
            label_gap = (font_px * .55 + 3.0) / zoom
            rule_width = 2.0 / zoom
        else:
            font.setPixelSize(max(1, round(min(column, row) * 0.20)))
            top_pad, left_pad = .13 * row, .10 * column
            bottom_pad, label_gap, rule_width = .06 * row, .05 * row, max(1, row * .025)
        labels = QPainterPath()
        for axis in (0, 1):
            for index, cell_start, center in self.cells(axis, clip):
                if index < 0:
                    continue
                if follow:
                    start, end = (clip.left(), clip.right()) if axis == 0 else (clip.top(), clip.bottom())
                    visible_start = max(cell_start, start)
                    visible_end = min(cell_start + self.step[axis], end)
                    if (visible_end - visible_start) * zoom < font_px * 1.25:
                        continue
                    center = (visible_start + visible_end) / 2
                if axis == 0:
                    label, x, y = str(index + 1), center, clip.top() + top_pad
                else:
                    label, x, y = chr(ord('a') + index), clip.left() + left_pad, center
                glyph = QPainterPath()
                glyph.addText(QPointF(), font, label)
                center = QPointF(x, y) - glyph.boundingRect().center()
                labels.addPath(glyph.translated(center))
        outline = QPen(QColor(247, 249, 252, 205), 2)
        outline.setCosmetic(True)
        painter.strokePath(labels, outline)
        painter.fillPath(labels, QColor(15, 20, 26))
        # A complete cell anchors both ends of the scale bar to the lattice.
        left, right = self.scale_bar_span(clip)
        distance = self.metres * (right - left) / column
        bottom = clip.bottom() - bottom_pad
        label = QPainterPath()
        label.addText(QPointF(), font, self._scale_label(distance))
        label.translate((left + right) / 2 - label.boundingRect().center().x(),
                        bottom - label_gap - label.boundingRect().bottom())
        painter.strokePath(label, outline)
        painter.fillPath(label, QColor(15, 20, 26))
        painter.setPen(QPen(QColor(15, 20, 26), rule_width))
        painter.drawLine(QPointF(left, bottom), QPointF(right, bottom))
        painter.restore()


class MapView(QGraphicsView):
    active_scheme_changed = Signal()
    # 归一化半径(= 可视区边长 × 比例, 换图时重算)变化 → 通知主窗口, 判定与画的是同一个圈
    guard_radius_changed = Signal(float)
    overlay_items_changed = Signal()      # 叠加显示开关变了 → 主窗口把开关存进 ui_state.json
    display_settings_changed = Signal()
    fixed_crop_changed = Signal(bool)
    follow_player_changed = Signal(bool)   # 只保存用户选择，不保存本局暂停
    interaction_changed = Signal()
    bomb_target_changed = Signal(object)   # (x, y) 归一化坐标；None = 已清除

    def __init__(self, win: "MainWindow", parent=None):
        super().__init__(parent)
        self.win = win
        self.setRenderHint(QPainter.Antialiasing)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self._pan_position = None
        self._select_origin = None
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._clipboard = None
        self._menu_position = None
        self._references = []
        self._reference_group = None
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._scene.setItemIndexMethod(QGraphicsScene.NoIndex)

        self._base: QGraphicsPixmapItem | None = None
        self._base_opacity = 1.0
        self._radio_info = None
        self._radio_timer = QTimer(self)
        self._radio_timer.setInterval(100)
        self._radio_timer.timeout.connect(self._update_radio_overlay)
        self._radio_timer.start()
        self.adaptive = AdaptiveView(self)
        self.fixed_crop = False
        self._fixed_crop_applied = False
        self._fixed_frame = None
        self._public_level = None
        self._laying_out_crop = False
        self._fixed_grid = FixedMapGrid(self)
        self._fixed_grid.setZValue(1)
        self._fixed_grid.setAcceptedMouseButtons(Qt.NoButton)
        self._fixed_grid.hide()
        self._scene.addItem(self._fixed_grid)
        self._task_crop = QGraphicsRectItem()
        pen = QPen(QColor("#f2c94c"), 2, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._task_crop.setPen(pen)
        self._task_crop.setBrush(Qt.NoBrush)
        self._task_crop.setZValue(44)
        self._task_crop.setAcceptedMouseButtons(Qt.NoButton)
        self._task_crop.hide()
        self._scene.addItem(self._task_crop)
        self._img_w = 512.0
        self._img_h = 512.0
        self._marker_items: dict[str, MarkerItem] = {}
        self._sniper_sites = {}
        self._hover_site = None
        self._focused_site = None
        self._scene.selectionChanged.connect(self.refresh_sniper_focus)
        self._selection_dim = True
        self._selection_timer = QTimer(self)
        self._selection_timer.setInterval(450)
        self._selection_timer.timeout.connect(self._blink_selected_markers)
        self._area_items: dict[str, AreaItem] = {}
        self._spawn_area_items: list[AreaItem] = []
        self._spawn_areas = ()
        self._spawn_bounds = None
        self._area_boundaries = AreaBoundaryOverlay()
        self._area_boundaries.setZValue(PLAYER_LAYER + 1.0)
        self._scene.addItem(self._area_boundaries)
        self._area_editor: AreaEditor | None = None
        self._area_press = False
        self._path_items: list[SchemePathItem] = []
        self._scene_name: str | None = None
        self._scheme: Scheme | None = None

        # 地图对象图元(每帧重建)
        self._obj_items: list = []
        self._air_spawns = []
        self._zone_sweeps: list[tuple[QGraphicsPathItem, QPainterPath, QRectF]] = []
        self._zone_tracker = ZoneRespawnTracker()
        self._zone_candidates = ZoneCandidates()
        self._zone_ghost_labels: list = []          # (文字图元, 残影) —— 每秒刷新倒计时
        self._zone_ghost_timer = QTimer(self)
        self._zone_ghost_timer.setInterval(1000)
        self._zone_ghost_timer.timeout.connect(self._tick_zone_ghosts)
        self._zone_sweep_timer = QTimer(self)
        self._zone_sweep_timer.setInterval(50)
        self._zone_sweep_timer.timeout.connect(self._animate_zone_sweeps)
        self._guard_item: QGraphicsEllipseItem | None = None
        self._fire_control_items: list[FireControlMarker] = []
        self._fire_control_guides: list[QGraphicsLineItem] = []
        self._fire_control_red = True
        self._fire_control_timer = QTimer(self)
        self._fire_control_timer.setInterval(1000)
        self._fire_control_timer.timeout.connect(self._blink_fire_control)
        self._bomb_target: tuple[float, float] | None = None
        self.fire = FireController(self)
        self._bomb_attached = False          # 是否附着在地图上的轰炸点(bombing_point)
        self._terminal_press = None       # 中键按下点(未拖动才算火控点操作)
        self._bomb_items: list[BombTargetMarker] = []
        self._bomb_guides: list[QGraphicsLineItem] = []
        self._heading_cache: tuple[float, float] | None = None   # (航向, 采样时刻)
        self._player_obj: MapObj | None = None
        self._last_player_xy: tuple[float, float] | None = None
        self._flight_position: tuple[float, float] | None = None
        self._flight_delta: tuple[float, float] | None = None
        # 这一帧对象是不是"没有实时数据"(缓存的静态要素 / 上一帧保留) ⇒ 淡显, 不冒充实时
        self._objs_stale: bool = False

        # 玩家轨迹与仅依赖相邻帧的队友轨迹分别保存。
        self._tracks: dict[str, TrackState] = {}
        self._player_trail_items = []
        for color, width, layer in (("#181818", 4.0, 27.0), ("#ffffff", 2.0, 28.0)):
            pen = QPen(QColor(color), width)
            pen.setCosmetic(True)
            pen.setCapStyle(Qt.RoundCap)
            # 长轨迹每个转角都生成圆弧时会显著拖慢重绘，端点保留圆头。
            pen.setJoinStyle(Qt.BevelJoin)
            item = self._scene.addPath(QPainterPath(), pen, QBrush(Qt.NoBrush))
            item.setZValue(layer)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._player_trail_items.append(item)
        self._teammate_icon_losses = TeammateIconLossTracker()
        self._teammate_death_matcher = TeammateDeathMatcher()
        self._teammate_positions: list[Observation] = []
        self._teammate_frame_at: float | None = None
        self._teammate_segments: deque[tuple[float, Position, Position]] = deque()
        self._teammate_aircraft_segments: deque[tuple[float, Position, Position]] = deque()
        self._teammate_trail_items: list[QGraphicsPathItem] = []
        for color, width, layer in ((QColor(14, 21, 32, 205), 3.2, 8.8),
                                    (QColor(113, 170, 255, 235), 1.6, 8.9)):
            pen = QPen(color, width)
            pen.setCosmetic(True)
            pen.setCapStyle(Qt.RoundCap)
            item = self._scene.addPath(QPainterPath(), pen, QBrush(Qt.NoBrush))
            item.setZValue(layer)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._teammate_trail_items.append(item)
        self._trail_timer = QTimer(self)
        self._trail_timer.setInterval(200)
        self._trail_timer.timeout.connect(self._expire_trails)

        # 自己的阵亡标记保留到清场，队友标记按每次阵亡独立计时。
        self._event_items: list = []
        self._teammate_deaths: list[TeammateDeath] = []
        self._teammate_death_items: list[QGraphicsPathItem] = []
        self._teammate_death_timer = QTimer(self)
        self._teammate_death_timer.setSingleShot(True)
        self._teammate_death_timer.setTimerType(Qt.PreciseTimer)
        self._teammate_death_timer.timeout.connect(self._expire_teammate_deaths)

        # 设置(由主窗口同步)
        self.settings = DisplaySettings()
        self.follow_paused = False

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx)

        self._zoom = 1.0
        self._last_objs: list[MapObj] = []      # 最近一帧地图对象, 重绘/缩放时复用
        self._public_layout = False
        self._arcade_preview = None
        self._fit_locked = False                # 用户手动调过视角后, 自动整图 fit 不再抢
        self._aircraft_active = False           # 由已确认的本人载具类型更新
        self.air_map_active = False             # 当前显示的底图类型独立于本人载具
        self.follow_zoom = DEFAULT_FOLLOW_ZOOM
        self._strip_h = 0                       # 地图下方留给叠加仪表的余量高度(px)
        self._unit_prev: list[tuple[float, float, str, str]] = []   # 上一帧单位位置(算路径切线用)
        self._unit_current: list[tuple[float, float, str, str]] = []
        # 警戒圈(威胁告警"附近"半径的可视化, 用户可选)
        # 地图网格大小各异，警戒圈按可视区边长与比例计算。
        # 好处: 圈的屏幕直径 = 2 × 半径比例 × 视口边长, 与底图分辨率(2048²/4096²)、
        # 换图换局、地图缩放全都无关 —— 换图后不再"突然变大变小"。
        self._guard_ratio: float = 0.10    # 面板上那个比例
        self._guard_radius: float = 0.10   # 实际归一化半径 = side × ratio(换图时重算)
        self._connect_from: str | None = None   # 点选连线的起点标点 ID
        self._last_marker_type: str | None = None
        self._quick_press = None
        self._editor_press = False

        # 叠加层(视口子控件): 姿态仪在右上角, 仪表栈在左上角, 不随缩放变形
        self.overlay = MapOverlay(getattr(win, "cfg", None), parent=self.viewport())
        self.overlay.lower()

        # 实时帧缺失时，在地图视口内显示状态。
        self._banner = QLabel(self.viewport())
        self._banner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._banner.setStyleSheet(
            "QLabel{background:rgba(0,0,0,160);color:#ffd60a;"
            "padding:4px 10px;border-radius:6px;font-size:12px;}")
        self._banner.setVisible(False)
        self._banner_text: str = ""        # 横幅内容(不看控件可见性, 便于测试与逻辑判断)
        # 位于 viewport 外，手机端单独排版，避免镜像铺满时文字被裁掉或重复绘制。
        self._map_data_hint = QLabel(self)
        self._map_data_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._map_data_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._map_data_hint.setWordWrap(True)
        self._map_data_hint.setStyleSheet(
            "QLabel{background:rgba(20,23,28,235);color:#ffd478;border:1px solid #b98430;"
            "padding:6px 10px;border-radius:6px;font-size:13px;}")
        self._map_data_hint.hide()

        self._ticket_eta = QLabel(self.viewport())
        self._ticket_eta.setObjectName("ticketEta")
        self._ticket_eta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._ticket_eta.setStyleSheet(
            "QLabel {background:rgba(12,17,24,220);color:#eaf1f9;"
            "border:1px solid #405165;border-radius:7px;"
            "padding:4px 10px;font-size:13px;font-weight:600;}")
        self._ticket_eta.hide()

    def set_ticket_eta(self, seconds: int | None) -> None:
        label = self._ticket_eta
        if seconds is None:
            label.hide()
            return
        minutes, seconds = divmod(seconds, 60)
        text = (tr("预计结束 {0:02d}:{1:02d}", minutes, seconds)
                if minutes or seconds else tr("预计即将结束"))
        if text == label.text() and not label.isHidden():
            return
        label.setText(text)
        label.adjustSize()
        label.show()
        self._place_ticket_eta()

    def _place_ticket_eta(self) -> None:
        label = getattr(self, "_ticket_eta", None)
        if label is not None and not label.isHidden():
            label.move(max(0, (self.viewport().width() - label.width()) // 2), 8)
            label.raise_()

    # ---- "没有实时数据"的横幅 ----
    def _set_banner(self, text: str | None) -> None:
        b = getattr(self, "_banner", None)
        if b is None:
            return
        self._banner_text = str(text or "")
        if text:
            b.setText(text)
            b.setVisible(True)
            b.adjustSize()
            self._place_banner()
        else:
            b.setVisible(False)

    def set_map_data_hint(self, text: str) -> None:
        hint = self._map_data_hint
        if hint.text() == text:
            return
        hint.setText(text)
        hint.setVisible(bool(text))
        self._place_banner()

    def _place_banner(self) -> None:
        hint = getattr(self, "_map_data_hint", None)
        if hint is not None and not hint.isHidden():
            vp = self.viewport().geometry()
            width = min(max(1, vp.width() - 16), 380)
            height = hint.heightForWidth(width)
            hint.setGeometry(vp.x() + (vp.width() - width) // 2,
                             vp.y() + max(8, vp.height() - height - 48), width, height)
            hint.raise_()
        b = getattr(self, "_banner", None)
        if b is None or not b.isVisible():
            return
        vp = self.viewport()
        b.adjustSize()
        # 放**底部居中**: 顶部左右两侧分别被仪表栈(左)和姿态仪(右)占着, 会撞在一起
        x = max(8, (vp.width() - b.width()) // 2)
        y = max(8, vp.height() - b.height() - 12)
        b.move(x, y)
        b.raise_()

    def banner_text(self) -> str:
        """当前横幅文字(测试用; 空表示没有提示)。"""
        return getattr(self, "_banner_text", "")

    def _update_radio_overlay(self):
        store = getattr(self.win, "_radio_alerts", None)
        if store is not None and store.alerts:
            self.viewport().update()

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        paint_radio_alerts(self, painter)
        self.adaptive.paint(painter)
        if (workspace := getattr(self, "replay_workspace", None)) is not None:
            workspace.paint(painter)

    def set_base_opacity(self, percent: int) -> None:
        self._base_opacity = percent / 100
        if self.adaptive.active:
            self.adaptive.layer.setOpacity(self.adaptive.camera.opacity * self._base_opacity)
        if self._base is not None:
            self._base.setOpacity(self._base_opacity)

    # ---- 叠加层接口 ----
    def set_attitude(self, att: Attitude | None) -> None:
        self.overlay.set_attitude(att)

    def set_telemetry(self, st: StateSample | None) -> None:
        self.overlay.set_telemetry(st)

    def set_online(self, online: bool) -> None:
        self.overlay.set_online(online)
        if not online:
            self._record_flight_position(None)
            self.clear_fire_control_guides()
            self._refresh_bomb_target(self._last_objs)

    def _ratio_to_radius(self, ratio: float) -> float:
        """比例(占可视区边长) → 归一化半径。还没 fit 过就按整张图算。"""
        side = self._square_viewport() / max(self._zoom * self._img_w, 1e-6) if self._base else 1.0
        return min(RADIUS_MAX, max(RADIUS_MIN, float(ratio) * max(side, 1e-6)))

    def set_guard_ratio(self, ratio: float) -> None:
        """按可视区边长与设定比例计算警戒半径。

        格子大小逐图不同，所以按可视区计算。屏幕直径 = 2 × 比例 × 视口边长，
        与底图分辨率、换图换局、地图缩放全部无关。
        """
        self._guard_ratio = min(0.50, max(0.01, float(ratio)))
        self.set_guard_radius(self._ratio_to_radius(self._guard_ratio))

    def set_guard_radius(self, r: float) -> None:
        """立即按归一化半径重画，并回传判定使用的同一个半径。"""
        self._guard_radius = min(RADIUS_MAX, max(RADIUS_MIN, float(r)))
        if self._last_objs:
            self.set_map_objects(self._last_objs, record_tracks=False, stale=self._objs_stale,
                                 public_layout=self._public_layout)
        self.guard_radius_changed.emit(self._guard_radius)

    def _pin_overlay(self) -> None:
        """把叠加层钉回视口原位。

        QGraphicsView::scrollContentsBy 内部走 viewport()->scroll(), 而 QWidget::scroll()
        会**连带移动 viewport 的子控件** —— 不重新钉住, HUD 就跟着地图一起漂走:
        开"跟随玩家"时地图每帧都在滚, 姿态仪会越飞越远直到看不见(实测被推到 (-291,-351))。
        """
        ov = getattr(self, "overlay", None)
        if ov is None:
            return
        vp = self.viewport()
        geo = QRect(0, 0, vp.width(), vp.height())
        if ov.geometry() != geo:
            ov.setGeometry(geo)
        if hasattr(ov, "set_strip"):
            ov.set_strip(self.hud_strip_height())    # 下方余量实时同步给仪表条
        ov.update()
        self._place_banner()                         # 状态横幅同样是视口子控件, 要一起钉住
        self._place_ticket_eta()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self._pin_overlay()               # 每次滚动都钉回来(跟随玩家时是 5Hz)
        # Follow labels are anchored to the visible edge, so a raster scroll
        # would leave stale glyphs in the blitted area. Repaint instead.
        grid = getattr(self, "_fixed_grid", None)
        if grid is not None and grid.follow and grid.isVisible():
            self.viewport().update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._pin_overlay()
        if isinstance(getattr(self, '_area_editor', None), SectorEditor):
            self._area_editor.place_panel()
        if self._laying_out_crop:
            return
        if self.adaptive.active:
            if not self.adaptive.paused:
                self.adaptive.apply(self.adaptive.camera)
                self._refresh_fitted_view()
            return
        if self.fixed_crop and self._base is not None:
            if not self._layout_fixed_crop(preserve_location=True):
                self.fit_whole_map()
            return
        if self._area_editor:
            return
        if self._arcade_preview and self._public_layout:
            self._fit_square_view(*self._arcade_preview)
            return
        # 离线规划没有实时玩家，保留跟随偏好时也应让完整底图适应新窗口。
        if self.follow_active and getattr(self.win, "_map_locked", False):
            self.fit_whole_map()
        elif self.follow_active:
            self.refresh_display()
        elif self._base is not None and not self._fit_locked:
            self.fit_whole_map()
        elif self._base is not None:
            self.set_guard_radius(self._ratio_to_radius(self._guard_ratio))

    # ---- 视角锁定 ----
    @property
    def follow_active(self) -> bool:
        return self.settings.follow_player and not self.follow_paused and not self.adaptive.active

    def user_adjusted_view(self) -> None:
        """手动查看地图只暂停本局跟随，保留跨局和重启偏好。"""
        self._arcade_preview = None
        self._fit_locked = True
        if self.adaptive.active:
            self.adaptive.pause()
        else:
            self.follow_paused = self.settings.follow_player
        if self._fixed_grid.isVisible() and not self.fixed_crop:
            self._fixed_grid.hide()
            self.viewport().update()
        self.display_settings_changed.emit()

    def reset_fit_lock(self, *, new_battle: bool = False) -> None:
        """同局切换底图保留暂停，新局等新坐标到达再定位。"""
        if new_battle:
            self.follow_paused = False
            self._pan_position = self._terminal_press = None
            self.viewport().unsetCursor()
        self._fit_locked = self.follow_active
        self.display_settings_changed.emit()

    def set_follow_player(self, on: bool) -> None:
        on = bool(on)
        if on:
            self.set_fixed_crop(False)
        was_following = self.settings.follow_player
        self.settings.follow_player = on
        self.follow_paused = False
        if on:
            self._fit_locked = True
            self._layout_follow_grid()
            self.refresh_display()
        elif self._fixed_grid.isVisible() and not self.fixed_crop:
            self._fixed_grid.hide()
            self.viewport().update()
        if was_following != on:
            self.follow_player_changed.emit(on)
        self.display_settings_changed.emit()

    def set_follow_zoom(self, multiplier: float) -> None:
        low, high = FOLLOW_ZOOM_RANGE
        self.follow_zoom = min(high, max(low, multiplier))
        if self.follow_active:
            self.refresh_display()

    def _update_follow_scale(self) -> None:
        if self._base is None:
            return
        if not self._fixed_grid.isVisible() and self._fixed_grid_ready():
            self._layout_follow_grid()
        scale = self.follow_zoom * self._square_viewport() / self._img_w
        if scale == self._zoom and self._strip_h == 0:
            return
        self.resetTransform()
        self.scale(scale, scale)
        self._zoom = scale
        self._strip_h = 0
        self._rebuild_marker_sizes()
        # 本帧会按新缩放画圈，告警判定使用同一个归一化半径。
        self._guard_radius = self._ratio_to_radius(self._guard_ratio)
        self.guard_radius_changed.emit(self._guard_radius)
        self._pin_overlay()
        if self._fixed_grid.isVisible():
            self.viewport().update()

    def show_whole_map(self) -> None:
        if not self.adaptive.active:
            self.set_fixed_crop(False)
        self.user_adjusted_view()
        self.fit_whole_map()

    def set_fixed_crop(self, enabled: bool) -> None:
        if self.fixed_crop == enabled:
            return
        self.fixed_crop = enabled
        was_following = self.settings.follow_player
        if enabled:
            self.settings.follow_player = False
            self.follow_paused = False
            self._pan_position = None
            self.viewport().unsetCursor()
        if not self._layout_fixed_crop():
            self.fit_whole_map()
        if enabled and was_following:
            self.follow_player_changed.emit(False)
        self.fixed_crop_changed.emit(enabled)
        self.display_settings_changed.emit()

    def fixed_crop_active(self) -> bool:
        """Whether the view is actually cropped, not merely showing the grid.

        Follow mode shows the same grid item without changing the sceneRect or
        the pan/zoom locks, so visibility alone cannot mean fixed crop.
        """
        return self._fixed_crop_applied

    def set_map_info(self, info) -> None:
        if info == self._radio_info:
            return
        self._radio_info = info
        self._fixed_frame = fixed_map_frame(info, self._public_level)
        if self.adaptive.active:
            return
        if self.fixed_crop:
            if not self._layout_fixed_crop():
                self.fit_whole_map()
            self.display_settings_changed.emit()
        elif self.follow_active:
            self._layout_follow_grid()
            self.viewport().update()
        elif self._fixed_grid.isVisible():
            self._fixed_grid.hide()
            self.viewport().update()

    def clear_map_grid(self) -> None:
        was_adaptive = self.adaptive.active
        self.adaptive.clear()
        self._radio_info = None
        self._fixed_frame = None
        self._public_level = None
        was_cropped = self._fixed_crop_applied
        if was_cropped or self._fixed_grid.isVisible():
            self._clear_fixed_crop_layout()
        if was_cropped or was_adaptive:
            self.fit_whole_map()
            self.display_settings_changed.emit()
        elif self.follow_active:
            self.viewport().update()

    def set_task_crop(self, bounds) -> None:
        self._task_crop.hide()
        bounds = task_crop_bounds(bounds)
        if bounds is None:
            return
        left, top, right, bottom = bounds
        self._task_crop.setRect(QRectF(left * self._img_w, top * self._img_h,
                                      (right - left) * self._img_w, (bottom - top) * self._img_h))
        self._task_crop.show()

    def _fixed_grid_ready(self) -> bool:
        info = self._radio_info
        return bool(self._base is not None and self._fixed_frame is not None and info is not None
                    and all(math.isfinite(step) and step > 0 for step in info.grid_steps))

    def _clear_fixed_crop_layout(self) -> None:
        self._fixed_crop_applied = False
        if self._fixed_grid.isVisible():
            self._fixed_grid.hide()
        self._fixed_grid.set_crop_view(None)
        self.setSceneRect(QRectF())
        self._laying_out_crop = True
        try:
            self.setViewportMargins(0, 0, 0, 0)
        finally:
            self._laying_out_crop = False

    def _layout_follow_grid(self) -> bool:
        """Show the shared grid over the full map scene, clipped at paint time."""
        if not (self.follow_active and self._fixed_grid_ready()):
            if self._fixed_grid.isVisible() and not self.fixed_crop:
                self._fixed_grid.hide()
            return False
        if self._fixed_crop_applied:
            self._clear_fixed_crop_layout()
        left, top, right, bottom = self._fixed_frame.bounds
        area = QRectF(left * self._img_w, top * self._img_h,
                      (right - left) * self._img_w, (bottom - top) * self._img_h)
        self._fixed_grid.configure(area, self._fixed_frame, self._radio_info,
                                   self._img_w, self._img_h, follow=True)
        self._fixed_grid.show()
        self.viewport().update()
        return True

    def _position_fixed_crop(self, area: QRectF, scale: float) -> None:
        """Place the crop rectangle without changing its size or zoom."""
        self._fixed_grid.set_crop_view(area)
        self.setSceneRect(area)
        transform = QTransform.fromScale(scale, scale)
        transform.translate(-area.left(), -area.top())
        self.setTransform(transform)

    def _layout_fixed_crop(self, *, preserve_location: bool = False) -> bool:
        if not (self.fixed_crop and not self.adaptive.active and self._fixed_grid_ready()):
            if self._fixed_crop_applied or self._fixed_grid.isVisible():
                self._clear_fixed_crop_layout()
            return False

        left, top, right, bottom = self._fixed_frame.bounds
        area = QRectF(left * self._img_w, top * self._img_h,
                      (right - left) * self._img_w, (bottom - top) * self._img_h)
        keep = False
        if preserve_location and self._fixed_crop_applied:
            calibrated = self._fixed_grid.rect()
            keep = (abs(calibrated.left() - area.left()) < 1e-6
                    and abs(calibrated.top() - area.top()) < 1e-6
                    and abs(calibrated.width() - area.width()) < 1e-6
                    and abs(calibrated.height() - area.height()) < 1e-6)
        box = area
        if keep:
            current = self.sceneRect()
            if (current.isValid() and not current.isEmpty()
                    and abs(current.width() - area.width()) < 1e-6
                    and abs(current.height() - area.height()) < 1e-6):
                box = QRectF(current)             # 窗口尺寸变化不丢失边缘平移
        room = self.contentsRect()
        width, height = max(1, room.width()), max(1, room.height())
        scale = min(width / box.width(), height / box.height())
        pad_x = width - max(1, round(scale * box.width()))
        pad_y = height - max(1, round(scale * box.height()))
        self._laying_out_crop = True
        try:
            self.setViewportMargins(pad_x // 2, 0, pad_x - pad_x // 2, pad_y)
            self._fixed_grid.configure(area, self._fixed_frame, self._radio_info, self._img_w, self._img_h)
            self._fixed_grid.show()
            self._fixed_crop_applied = True
            self._position_fixed_crop(box, scale)
            self._strip_h = 0
            # 重绘现有对象时不得触发边缘平移: 固定裁切先精确落在标定框上,
            # 只有之后真正到达的实时帧才移动裁切。
            self._refresh_fitted_view()
        finally:
            self._laying_out_crop = False
        return True

    def end_editing(self) -> None:
        self.cancel_area_edit()
        self.cancel_connect()
        self._hint(tr("已结束编辑"), 3000)

    def has_active_plan_edit(self) -> bool:
        return bool(self._area_editor or self._connect_from
                    or self._quick_press is not None
                    or isinstance(self._scene.mouseGrabberItem(), MarkerItem))

    def set_air_map_active(self, active: bool) -> None:
        if active == self.air_map_active:
            return
        self.air_map_active = active
        self.display_settings_changed.emit()

    def set_aircraft_active(self, active: bool) -> None:
        """驾驶飞机时隐藏阵亡标记。"""
        active = bool(active)
        if active == self._aircraft_active:
            return
        self._aircraft_active = active
        self._fixed_grid.update()
        self.viewport().update()
        if not active and self._bomb_guidance_live():
            self.clear_bomb_target()
            self._terminal_press = None
        self._refresh_death_marker_visibility()
        self.display_settings_changed.emit()

    def _square_viewport(self) -> int:
        """可视正方形区域的边长(px)：不再用 viewportMargins 裁方（那样会留下上下空白）。"""
        vp = self.viewport()
        return max(1, min(vp.width(), vp.height()))

    def hud_strip_height(self) -> int:
        """地图下方留给叠加仪表的余量高度（px）。宽视口时为 0。"""
        return int(getattr(self, "_strip_h", 0))

    def px_to_scene(self, screen_px: float) -> float:
        """屏幕像素 -> 场景单位。

        图元尺寸必须**屏幕恒定**：底图实测 2048²、fit 后缩放 ≈0.46，若按场景单位给 7~11px，
        屏幕上只剩 3~5px —— 这就是"占领区/队友图标太小"的根因。官方前端同样是屏幕像素
        （玩家箭头 l=25、图标 bold 18pt）。
        """
        return float(screen_px) / max(float(self._zoom), 1e-6)

    def _pan_fixed_crop(self, px: float, py: float) -> None:
        """Follow a player near the edge while keeping the relevant grid in view."""
        if (not self.fixed_crop_active() or self._area_editor is not None
                or self._laying_out_crop
                or not (0 <= px <= self._img_w and 0 <= py <= self._img_h)):
            return
        box = self.sceneRect()
        if box.isEmpty():
            return
        coverage = self._fixed_grid.playable or self._fixed_grid.rect()

        def origin(position, start, size, image_size, first, last):
            desired = min(max(start, position - .85 * size), position - .15 * size)
            first, last = min(first, position), max(last, position)
            if last - first <= size + 1e-6:
                desired = min(max(desired, last - size), first)
            return min(max(desired, 0.0), max(0.0, image_size - size))

        target_left = origin(px, box.left(), box.width(), self._img_w, coverage.left(), coverage.right())
        target_top = origin(py, box.top(), box.height(), self._img_h, coverage.top(), coverage.bottom())
        if abs(target_left - box.left()) <= 1e-6 and abs(target_top - box.top()) <= 1e-6:
            return
        self._position_fixed_crop(
            QRectF(target_left, target_top, box.width(), box.height()), self._zoom)

    def _refresh_fitted_view(self) -> None:
        self._zoom = float(self.transform().m11())
        self._rebuild_marker_sizes()          # 标点尺寸随缩放而变(封顶), 尺寸真变了才重建
        # 可视区边长变了 ⇒ 按"边长 × 比例"重算半径(圈的屏幕大小因此恒定), 并同步判定
        self._guard_radius = self._ratio_to_radius(getattr(self, "_guard_ratio", 0.10))
        if self._last_objs:
            self.set_map_objects(self._last_objs, record_tracks=False, stale=self._objs_stale,
                                 public_layout=self._public_layout)
        self._pin_overlay()
        self.guard_radius_changed.emit(self._guard_radius)

    def fit_whole_map(self) -> None:
        """完整底图顶部对齐；普通视角只显示整图，不再拟合任务活动区。"""
        self._arcade_preview = None
        self._fit_square_view(.5, .5, 1.)

    def set_arcade_preview(self, square) -> None:
        if square:
            self._arcade_preview = square
            self._fit_square_view(*square)

    def _fit_square_view(self, cx, cy, side) -> None:
        if self.fixed_crop_active() or self._base is None:
            return
        vp = self.viewport()
        vw, vh = max(1, vp.width()), max(1, vp.height())
        square = min(vw, vh)
        scale = square / (side * max(self._img_w, 1.0))
        if scale <= 0:
            return
        self.setViewportMargins(0, 0, 0, 0)          # 清掉旧版"裁方"留下的边距
        self.resetTransform()
        self.scale(scale, scale)
        world_top = cy - side / 2.0
        visible_h = vh / scale / max(self._img_h, 1.0)   # 视口高度换算成归一化高度
        self.centerOn(cx * self._img_w, (world_top + visible_h / 2.0) * self._img_h)
        self._strip_h = max(0, vh - square) if side == 1 else 0
        self._refresh_fitted_view()

    # ---- 缩放 ----
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            # 中键: 单点不动 = 设置/清除火控点; 拖动 = 平移地图(和上游一致)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            player = next((o for o in self._last_objs if o.is_player and not o.is_segment), None)
            self._terminal_press = (e.position().toPoint()
                                    if self._bomb_guidance_live() and player is not None
                                    and player.type == "aircraft" else None)
            if self.fixed_crop_active():
                e.accept()
                return
            self._pan_position = e.position().toPoint()
            if self._terminal_press is None:
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.MouseButton.RightButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            e.accept()
            return
        if self._area_editor and e.button() == Qt.MouseButton.LeftButton:
            self._area_press = True
            self._area_editor.press(e.position().toPoint())
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and getattr(
                e, "modifiers", lambda: Qt.KeyboardModifier.NoModifier)() & Qt.KeyboardModifier.ShiftModifier:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._quick_press = e.position().toPoint()
            e.accept()
            return
        if self._connect_from and e.button() == Qt.MouseButton.LeftButton:
            self._editor_press = True
            # 点选连线: 直接点地图上的目标标点即可(比从"点1 (a1b2c3)"这种列表里挑直观得多)
            it = self.itemAt(e.position().toPoint())
            if isinstance(it, MarkerItem) and it.marker.id != self._connect_from:
                src, self._connect_from = self._connect_from, None
                self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
                self._add_path(src, it.marker.id)
                self.interaction_changed.emit()
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            pos = e.position().toPoint()
            if not e.modifiers() & Qt.KeyboardModifier.ControlModifier and isinstance(self.itemAt(pos), MarkerItem):
                super().mousePressEvent(e)
                return
            self._select_origin = pos
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        pressed = self._terminal_press
        if pressed is not None:
            if (pos - pressed).manhattanLength() < QApplication.startDragDistance():
                e.accept()
                return
            self._terminal_press = None       # 拖起来了 -> 当平移, 不设火控点
            if self._pan_position is not None:
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._pan_position is not None:
            delta = pos - self._pan_position
            if self.follow_active and delta.manhattanLength() < QApplication.startDragDistance():
                e.accept()
                return
            self._pan_position = pos
            if not delta.isNull():
                self.user_adjusted_view()
                for bar, amount in ((self.horizontalScrollBar(), delta.x()), (self.verticalScrollBar(), delta.y())):
                    bar.setValue(bar.value() - amount)
            e.accept()
            return
        if self._select_origin is not None:
            if (pos - self._select_origin).manhattanLength() > 4:
                self._band.setGeometry(QRect(self._select_origin, pos).normalized())
                self._band.show()
            e.accept()
            return
        if self._area_editor:
            self._area_editor.move(pos)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            pressed, self._terminal_press = self._terminal_press, None
            self._pan_position = None
            self.viewport().unsetCursor()
            pos = e.position().toPoint()
            if pressed is not None and (pos - pressed).manhattanLength() < QApplication.startDragDistance():
                self._set_bomb_target_at(pos, exact=bool(e.modifiers() & Qt.ShiftModifier))
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self._select_origin is not None:
            origin, self._select_origin = self._select_origin, None
            pos = e.position().toPoint()
            self._band.hide()
            box = (pos - origin).manhattanLength() > 4
            if box:
                hits = [it for it in self.items(QRect(origin, pos).normalized()) if self._editable_annotation(it)]
            else:
                annotations = [it for it in self.items(pos) if self._editable_annotation(it)]
                item = self._annotation_at(pos, annotations)
                hits = [item] if item is not None else []
            toggle = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            with QSignalBlocker(self._scene):
                if not toggle:
                    self._scene.clearSelection()
                for it in hits:
                    it.setSelected(not (toggle and it.isSelected()))
            self._scene.selectionChanged.emit()
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self._area_press:
            self._area_press = False
            if self._area_editor:
                self._area_editor.release(e.position().toPoint())
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self._quick_press is not None:
            pressed, self._quick_press = self._quick_press, None
            e.accept()
            if (e.position().toPoint() - pressed).manhattanLength() <= 4:
                self.quick_marker(e.position().toPoint())
            return
        if e.button() == Qt.MouseButton.LeftButton and self._editor_press:
            self._editor_press = False
            e.accept()
            return
        super().mouseReleaseEvent(e)
        # 拖动标点后松手: 把新位置写回方案并重画连线
        if e.button() == Qt.MouseButton.LeftButton:
            self._sync_dragged_markers()

    def _sync_dragged_markers(self) -> bool:
        """松手后扫描所有标点: 位置变了的写回归一化坐标, 然后重画连线并落盘。

        注意必须**每个都调用** sync_marker_pos(不能用 any() —— 那会在第一个变化处短路,
        剩下的标点就不回写了), 否则一次拖动多个点时会漏。
        """
        if not self._scheme or not self._marker_items:
            return False
        changed = False
        moved = {}
        for it in list(self._marker_items.values()):
            old = it.marker.cx, it.marker.cy
            if it.sync_marker_pos():
                area = self._sniper_sites.get(it.marker.id)
                if area:
                    try:
                        moved[area.id] = relocate(area, it.marker)
                    except ValueError:
                        it.marker.cx, it.marker.cy = old
                        it.setToolTip(it._tip())
                        continue
                changed = True
        if moved:
            self._scheme.areas = [moved.get(a.id, a) for a in self._scheme.areas]
            self._rebuild_areas()
        self._relayout_markers()
        if not changed:
            return False
        self._update_sniper_sites()
        try:
            self.win.persist_schemes()           # 松手才写盘(拖动过程中别每像素一次 I/O)
        except Exception:                        # noqa: BLE001 - 落盘失败不该打断界面
            pass
        return True

    def keyPressEvent(self, e):
        if self._area_editor:
            if e.key() == Qt.Key.Key_Escape:
                self.cancel_area_edit()
                return
            if e.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
                self._area_editor.commit()
                return
            if e.key() == Qt.Key.Key_Backspace:
                self._area_editor.undo()
                return
        if e.key() == Qt.Key.Key_Escape and self._connect_from:
            self.cancel_connect()              # Esc 取消连线
            return
        if e.key() == Qt.Key.Key_Escape and self._bomb_target is not None:
            self.fire.command("clear")
            return
        if (e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
                and e.modifiers() == Qt.KeyboardModifier.NoModifier):
            if not e.isAutoRepeat():
                self.delete_selected_annotations()
            e.accept()
            return
        super().keyPressEvent(e)

    def wheelEvent(self, event):
        if self.fixed_crop_active() or (self._area_editor and self._area_editor.pressed is not None):
            event.accept()
            return
        if event.modifiers() & Qt.ControlModifier:
            return
        steps = event.angleDelta().y() / 120.0
        if not steps or self._base is None:
            return
        workspace = getattr(self, 'replay_workspace', None)
        if workspace is not None:
            workspace.queue_zoom(steps, event.position())
            event.accept()
            return
        self.apply_wheel_zoom(self.wheel_target(self._zoom, steps))

    def wheel_target(self, start, steps):
        unit_scale = self._square_viewport() / max(self._img_w, 1.0)
        factor = start * (1.15 ** max(-20.0, min(20.0, steps)))
        return max(unit_scale / 4, min(unit_scale / 0.02, factor))

    def apply_wheel_zoom(self, factor):
        # After the first replay zoom, avoid rebuilding unrelated sidebar pages.
        already_manual = (getattr(self, 'replay_workspace', None) is not None
                          and self._fit_locked and not self.follow_active
                          and not self._fixed_grid.isVisible())
        if not self._area_editor and not already_manual:
            self.user_adjusted_view()
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        ratio = factor / self._zoom
        self.scale(ratio, ratio)
        self._zoom = factor
        self._rebuild_marker_sizes()          # 标点尺寸随缩放而变(封顶), 尺寸真变了才重建
        self.set_guard_radius(self._ratio_to_radius(self._guard_ratio))

    # ---- 底图 ----
    def set_scene_name(self, scene: str | None):
        if scene != self._scene_name:
            self.fire.nav.reset()
            self.cancel_area_edit()
            self.set_spawn_areas(())
            self.clear_bomb_target()
            self._terminal_press = None
            self._heading_cache = None
            self._record_flight_position(None)
            self.clear_fire_control_guides()
        self._scene_name = scene

    def load_image(self, img: QImage, *, new_scene: bool = False, map_info=None, public_level=None):
        self._radio_info = map_info
        self._public_level = public_level
        pm = QPixmap.fromImage(img)
        first = self._base is None
        dimensions_changed = first or (pm.width(), pm.height()) != (self._img_w, self._img_h)
        trail = self.player_trail_snapshot() if dimensions_changed and not first else None
        if self._base is None:
            self._base = self._scene.addPixmap(pm)
            self._base.setZValue(0.0)
            self._base.setOpacity(self._base_opacity)
        else:
            self._base.setPixmap(pm)
        self._img_w = max(pm.width(), 1)
        self._img_h = max(pm.height(), 1)
        self._scene.setSceneRect(0, 0, self._img_w, self._img_h)
        self._fixed_frame = fixed_map_frame(map_info, public_level)
        if trail is not None:
            self.restore_player_trail(trail)
        if dimensions_changed and (self._teammate_segments or self._teammate_aircraft_segments):
            self._redraw_teammate_trail()
        if dimensions_changed and self._teammate_deaths:
            self._redraw_teammate_deaths()
        if new_scene:
            # 换图/换场景: 旧场景的归一化坐标在新底图上没有意义
            self.fire.nav.reset()
            self._zone_candidates.reset()
            self.clear_bomb_target()
        self._refresh_fire_control_guides(self._last_objs)
        self._refresh_bomb_target(self._last_objs)
        self._relayout_markers()
        for item in chain(self._area_items.values(), self._spawn_area_items):
            item.layout_on_map(self._img_w, self._img_h)
        if self._area_editor:
            self._area_editor.redraw()
        if not self.fixed_crop and self._fixed_crop_applied:
            self._clear_fixed_crop_layout()
        if self.adaptive.active:
            return
        if self.fixed_crop:
            if not self._layout_fixed_crop():
                self.fit_whole_map()
            return
        if self.follow_active:
            self._layout_follow_grid()
            if (first or new_scene) and self._area_editor is None and (
                    self._player_obj is None or self._objs_stale):
                self.fit_whole_map()
            elif dimensions_changed:
                self.refresh_display()
        else:
            if self._fixed_grid.isVisible():
                self._fixed_grid.hide()
            if first or (self._area_editor is None and not self._fit_locked):
                self.fit_whole_map()
        self._rebuild_marker_sizes()          # 标点尺寸随缩放而变(封顶), 尺寸真变了才重建

    # ---- 地图对象渲染 ----
    def last_objects(self) -> list[MapObj]:
        """当前正在地图上画的那一帧对象(供主窗口判断"还有没有东西可留")。"""
        return list(self._last_objs)

    def show_waiting_for_map(self, message: str) -> None:
        self.set_map_data_hint("")
        self.clear_map_grid()
        self.clear_objects()
        if self._base is not None:
            self._scene.removeItem(self._base)
            self._base = None
        self._set_banner(message)

    def clear_objects(self, *, keep_zone_ghosts: bool = False, now: float | None = None) -> None:
        """**彻底**清空地图对象(离线选图/换图时用)。

        注意与"空帧"的区别: 空帧(游戏在部署/阵亡界面, `/map_obj.json` 返回 0 字节)
        只是**这一帧没有数据**, 见 `set_map_objects`。超过保留时限清理过期单位时传
        `keep_zone_ghosts=True`，只清掉单位和缓存、保留当前局战区残影及倒计时；
        换图/换局仍用默认的彻底清空，把残影也清掉。
        """
        if self.adaptive.active:
            self.adaptive.freeze()
        self._last_objs = []
        self._unit_prev.clear()
        self._unit_current.clear()
        self._teammate_positions.clear()
        self._teammate_icon_losses.reset()
        self._teammate_frame_at = None
        self._record_flight_position(None)
        self.clear_fire_control_guides()
        self._bomb_target = None
        self.fire.nav.reset()
        self._terminal_press = None
        self._clear_bomb_items()
        self._zone_sweep_timer.stop()
        self._zone_sweeps.clear()
        if keep_zone_ghosts:
            self._zone_tracker.expire(monotonic() if now is None else now)
        else:
            self._zone_tracker.reset()
            self._zone_candidates.reset()
        self._zone_ghost_labels.clear()
        self._zone_ghost_timer.stop()
        self._fire_control_timer.stop()
        self._fire_control_items.clear()
        self._fire_control_red = True
        self._public_layout = False
        if self._arcade_preview:
            self.fit_whole_map()
        self._objs_stale = False
        for it in self._obj_items:
            self._scene.removeItem(it)
        self._obj_items.clear()
        self._air_spawns.clear()
        self._player_obj = None
        self._guard_item = None
        self.refresh_annotation_proximity()
        self._set_banner(None)
        if keep_zone_ghosts:
            self._add_zone_ghosts(False, now)

    def set_zone_respawn_seconds(self, seconds: float) -> None:
        self._zone_tracker.set_respawn_seconds(seconds)

    def _remove_zone_ghost_items(self) -> None:
        for it in list(self._obj_items):
            if it.data(0) != "zone_ghost":
                continue
            try:
                self._scene.removeItem(it)
            except RuntimeError:          # C++ 侧已销毁的图元
                pass
            self._obj_items.remove(it)
        self._zone_ghost_labels.clear()

    def expire_zone_ghosts(self, now: float | None = None) -> bool:
        """只按时间撤销过期残影，不采样、也不改变残影列表以外的地图对象。"""
        if not self._zone_tracker.expire(monotonic() if now is None else now):
            return False
        self._remove_zone_ghost_items()
        self._zone_ghost_timer.stop()
        self._add_zone_ghosts(self._public_layout, now)
        return True

    def _set_objs_opacity(self, stale: bool) -> None:
        """没有实时数据的那一帧统一淡显(0.55), 免得把缓存当成实时情报, 并在视口内提示原因。"""
        self._objs_stale = bool(stale)
        if stale:
            self.fire.nav.lost_at = None
            self.clear_fire_control_guides()
            self._refresh_bomb_target(self._last_objs)
        animate_zones = not stale and not self._public_layout and bool(self._zone_sweeps)
        for item, _, _ in self._zone_sweeps:
            item.setVisible(animate_zones)
        if not animate_zones:
            self._zone_sweep_timer.stop()
        else:
            self._animate_zone_sweeps()
            if not self._zone_sweep_timer.isActive():
                self._zone_sweep_timer.start()
        alpha = 0.55 if stale else 1.0
        for it in self._obj_items:
            try:
                it.setOpacity(0.0 if stale and it.data(0) in ("teammate_heading", "zone_candidate") else alpha)
            except RuntimeError:          # C++ 侧已销毁的图元
                pass
        self.refresh_spawn_fade()
        self.refresh_annotation_proximity()
        self._set_banner(tr(BANNER_STALE) if stale else None)

    def set_map_objects(self, objs: list[MapObj], *, record_tracks: bool = True,
                        stale: bool = False, public_layout: bool = False, ground_battle: bool = False):
        """画这一帧地图对象。

        部署和等待重生期间可能收到空响应。遇到空帧保留并淡显上一帧，
        需要清空时调用 `clear_objects()`。
        """
        objs = list(objs or ())
        if not objs or stale or public_layout:
            if self.adaptive.active:
                self.adaptive.freeze()
            self._record_flight_position(None)
            self._unit_prev.clear()
            self._unit_current.clear()
            self._teammate_positions.clear()
            self._teammate_icon_losses.reset()
            self._teammate_frame_at = None
        if not objs and self._last_objs:
            self._set_objs_opacity(True)      # 没有新数据: 保留上一帧, 只是淡显
            return
        if not objs:
            self._set_banner(tr(BANNER_EMPTY))    # 连上一帧都没有: 明说"在等实时帧"
            return
        self._last_objs = list(objs)          # 重绘/缩放时复用它
        self._public_layout = public_layout
        # 只替换图元，不重启定时器；高频遥测刷新不能把慢闪一直重置到红色。
        self._fire_control_items.clear()
        self._zone_sweeps.clear()
        # 清除上一帧对象图元(保留标点/轨迹/事件)
        for it in self._obj_items:
            self._scene.removeItem(it)
        self._obj_items.clear()
        self._air_spawns.clear()
        self._guard_item = None

        # 分类（占领点是"点+icon=capture_zone"，不是线段，也不是普通单位）
        def is_zone(o: MapObj) -> bool:
            return o.type == "capture_zone" or o.icon == "capture_zone"

        segs = [o for o in objs if o.is_segment and not is_zone(o)]
        def is_spawn(o: MapObj) -> bool:
            return o.type.startswith("respawn_base") or o.icon.startswith("respawn_base")

        spawns = [o for o in objs if not o.is_segment and is_spawn(o)]
        zones = [o for o in objs if not o.is_segment and is_zone(o)]
        targets = [o for o in objs if not o.is_segment and not is_zone(o)
                   and not is_spawn(o) and not o.is_player and target_kind(o)]
        fire_controls = [o for o in objs if is_fire_control(o)]
        units = [o for o in objs if not o.is_segment and not is_zone(o)
                 and not is_spawn(o) and not o.is_player and not target_kind(o)
                 and not is_fire_control(o)]
        if record_tracks and not stale and not public_layout:
            # 重绘界面时沿用两帧的位置，避免切换开关或缩放把位移算成零。
            self._unit_prev = self._unit_current
            self._unit_current = [(o.x, o.y, self._motion_type(o), o.side) for o in units]
        show_direction = (
            self.settings.teammate_heading and not stale and not public_layout and not self._aircraft_active
        )
        players = [o for o in objs if not o.is_segment and o.is_player]
        if not stale and not public_layout and players and players[0].type != "aircraft":
            self.clear_bomb_target()
            self._terminal_press = None
        if record_tracks and not stale and not public_layout:
            self._record_flight_position(players[0] if players else None)
            if self.adaptive.active:
                self.adaptive.observe(players[0] if players else None, objs)
        follow = bool(players and self.follow_active and not self._area_editor and not stale)
        if follow:
            self._update_follow_scale()

        # 渲染对象
        route = [o for o in segs if o.type == "race_route"]
        if public_layout and route:
            path = QPainterPath()
            path.moveTo(*self._seg_points(route[0])[:2])
            for point in route:
                path.lineTo(*self._seg_points(point)[2:])
            pen = QPen(QColor("#ffde82"), 2, Qt.DashLine)
            pen.setCosmetic(True)
            course = self._scene.addPath(path, pen)
            course.setZValue(5)
            course.setToolTip(tr("竞速赛道"))
            self._obj_items.append(course)
        for o in segs:
            if o.type == "race_route":
                continue
            it = self._add_segment(o); self._obj_items.append(it)
        for o in spawns:
            it = self._add_spawn(o, large=public_layout and len(spawns) in (2, 4)
                                 and not any(s.type == "airfield" for s in segs))
            self._obj_items.append(it)
        for o in zones:
            self._obj_items.extend(self._add_zone(o))
        for o in targets:
            self._obj_items.append(self._add_air_target(o))
        if not stale and not public_layout:
            live_zones = [(target_kind(o), o.x, o.y) for o in targets if target_kind(o) in ZONE_KINDS]
            if record_tracks:
                self._zone_tracker.update(live_zones, monotonic())
            if self.settings.zone_candidates:
                self._add_zone_candidates(live_zones)
        self._add_zone_ghosts(public_layout)
        for o in fire_controls:
            self._obj_items.append(self._add_fire_control(o))
        if not fire_controls:
            self._fire_control_timer.stop()
            self._fire_control_red = True
        for o in units:
            ground_kind = ground_symbol_kind(o)
            show_ring = show_direction and ground_kind is not None and o.side == "friend"
            heading = self._unit_heading(o) if show_ring or not ground_kind else None
            item = self._add_unit(o, ground_kind, heading)
            self._obj_items.append(item)
            if show_ring and heading is not None:
                ring = make_heading_ring(heading)
                ring.setPos(item.pos())
                ring.setZValue(item.zValue() - 0.1)
                self._scene.addItem(ring)
                self._obj_items.append(ring)

        # 玩家
        prev_player_xy = self._last_player_xy
        if players:
            p = players[0]
            self._player_obj = p
            px, py = p.x * self._img_w, p.y * self._img_h
            self._obj_items.append(self._add_player(p))
            if record_tracks and not stale and not public_layout:
                self._update_player_track(px, py, short_trail=ground_battle and p.type == "aircraft")
            self._last_player_xy = (px, py)
            # 同一个圈包含淡白填充和虚线边缘。
            if self.settings.guard_circle:
                self._guard_item = self._add_guard_circle(px, py)
                self._obj_items.append(self._guard_item)
            if follow:
                self.centerOn(px, py)
            elif not stale and not public_layout:
                self._pan_fixed_crop(px, py)
        else:
            # 玩家对象消失 -> 可能死亡
            if (record_tracks and not stale and not public_layout
                    and self._player_obj is not None and prev_player_xy is not None):
                st = self._tracks.get("__player__")
                if st is not None:
                    st.dead = True
                self._add_own_death_cross(*prev_player_xy)
            self._player_obj = None

        # 队友轨迹与死亡(基于友方单位)
        if record_tracks and not stale and not public_layout:
            self._update_teammate_tracks(units, ground_battle=ground_battle)
        # "缓存/上一帧"的那一帧淡显, 实时帧恢复不透明
        self._set_objs_opacity(stale)
        self._refresh_fire_control_guides(objs)
        self.fire.frame(record_tracks)
        self._refresh_bomb_target(objs)

    def _update_player_track(self, px: float, py: float, *, short_trail: bool):
        s = self.settings
        if not s.player_trail:
            return
        st = self._tracks.setdefault("__player__", TrackState())
        if st.dead:
            # 复活: 重置轨迹
            st.dead = False
            st.points.clear()
        now = monotonic()
        last = st.points[-1] if st.points else None
        connected = (last is not None and short_trail == (last.expires_at is not None)
                     and (last.expires_at is None or last.expires_at > now))
        # 坐标跳变只断开轨迹。
        if connected and math.dist(last.position, (px, py)) / self._img_w > s.trail_jump_thresh:
            st.points.clear()
            connected = False
        expires_at = now + GROUND_BATTLE_AIRCRAFT_TRAIL_SECONDS if short_trail else None
        self._append_player_track(st, TrackPoint((px, py), expires_at), connected)
        self._redraw_player_trail()

    def _append_player_track(self, st: TrackState, point: TrackPoint, connected: bool) -> None:
        point.segment = connected and bool(st.points)
        if point.segment and point.expires_at is not None and not self._trail_timer.isActive():
            self._trail_timer.start()
        st.points.append(point)
        if len(st.points) > self.settings.trail_max:
            st.points.popleft()
            if st.points:
                st.points[0].segment = False

    def _redraw_player_trail(self):
        # 最多 1500 个点共用一对图元，过期、跳变和车型切换处重新起笔。
        path = QPainterPath()
        track = self._tracks.get("__player__")
        if track is not None:
            for point in track.points:
                if point.segment:
                    path.lineTo(*point.position)
                else:
                    path.moveTo(*point.position)
        for item in self._player_trail_items:
            item.setPath(path)
            item.setVisible(self.settings.player_trail)

    def player_trail_snapshot(self):
        track = self._tracks.get("__player__")
        if track is None:
            return None
        points = tuple((point.position[0] / self._img_w, point.position[1] / self._img_h,
                        point.expires_at, point.segment) for point in track.points)
        return points, track.dead

    def restore_player_trail(self, snapshot) -> None:
        if snapshot is None:
            self._tracks.pop("__player__", None)
            self._redraw_player_trail()
            return
        points, dead = snapshot
        track = TrackState()
        now = monotonic()
        for x, y, expires_at, connected in points:
            point = TrackPoint((x * self._img_w, y * self._img_h), expires_at)
            self._append_player_track(track, point, connected and (expires_at is None or expires_at > now))
        track.dead = dead
        self._tracks["__player__"] = track
        self._redraw_player_trail()

    def _add_own_death_cross(self, px: float, py: float):
        if not self.settings.own_deaths:
            return
        col = QColor("#ff2d2d")
        pen = QPen(col, 2.5)
        pen.setCapStyle(Qt.RoundCap)
        r = 7
        l1 = self._scene.addLine(px - r, py - r, px + r, py + r, pen)
        l2 = self._scene.addLine(px - r, py + r, px + r, py - r, pen)
        for item in (l1, l2):
            item.setZValue(35.0)
            item.setData(0, "own_deaths")
            item.setVisible(not self._aircraft_active)
        self._event_items.extend((l1, l2))

    def _update_teammate_tracks(self, units: list[MapObj], *, ground_battle: bool):
        s = self.settings
        now = monotonic()
        previous = self._teammate_positions
        if self._teammate_frame_at is None or now - self._teammate_frame_at > TEAMMATE_FRAME_GAP_SECONDS:
            previous = []
        friends = [o for o in units if o.x is not None and o.y is not None and o.side == "friend"]
        current = [(self._motion_type(o), (o.x, o.y)) for o in friends]
        self._teammate_positions = current
        self._teammate_frame_at = now
        if s.teammate_deaths:
            losses = self._teammate_icon_losses.observe([(o.type, (o.x, o.y)) for o in friends], now)
            self._teammate_death_matcher.record_losses(losses)
        else:
            self._teammate_icon_losses.reset()
            self._teammate_death_matcher.reset()
        if s.teammate_trails:
            matches = match_teammates(previous, current, min(s.trail_jump_thresh, 0.02),
                                      air_distance=s.trail_jump_thresh)
            changed = False
            for old, new, continuous in matches:
                kind, end = current[new]
                start = previous[old][1]
                if not continuous or start == end:
                    continue
                if ground_battle and kind == "aircraft":
                    self._teammate_aircraft_segments.append((now, start, end))
                else:
                    self._teammate_segments.append((now, start, end))
                changed = True
            if changed:
                self._redraw_teammate_trail()
                if not self._trail_timer.isActive():
                    self._trail_timer.start()

    def _redraw_teammate_trail(self):
        path = QPainterPath()
        for _, (x1, y1), (x2, y2) in chain(self._teammate_segments, self._teammate_aircraft_segments):
            # 每段都从本队友的上一帧位置开始，Qt 不会连接不同线段的端点。
            path.moveTo(x1 * self._img_w, y1 * self._img_h)
            path.lineTo(x2 * self._img_w, y2 * self._img_h)
        for item in self._teammate_trail_items:
            item.setPath(path)
            item.setVisible(self.settings.teammate_trails)

    def _expire_trails(self):
        now = monotonic()
        teammate_changed = False
        for segments, seconds in ((self._teammate_segments, TEAMMATE_TRAIL_SECONDS),
                                  (self._teammate_aircraft_segments, GROUND_BATTLE_AIRCRAFT_TRAIL_SECONDS)):
            while segments and segments[0][0] <= now - seconds:
                segments.popleft()
                teammate_changed = True
        if teammate_changed:
            self._redraw_teammate_trail()
        timed_player_segments = False
        player_changed = False
        for track in self._tracks.values():
            for point in track.points:
                if point.segment and point.expires_at is not None:
                    if point.expires_at <= now:
                        point.segment = False
                        player_changed = True
                    else:
                        timed_player_segments = True
        if player_changed:
            self._redraw_player_trail()
        if not (timed_player_segments or self._teammate_segments or self._teammate_aircraft_segments):
            self._trail_timer.stop()

    def queue_teammate_death(self, name: str, match_time: float, local_time: float) -> None:
        if self.settings.teammate_deaths:
            self._teammate_death_matcher.record_death(name, match_time, local_time)

    def resolve_teammate_deaths(self, side_of, now: float) -> None:
        if self.settings.teammate_deaths:
            positions = self._teammate_death_matcher.match(side_of, now)
            if positions:
                self._record_teammate_deaths(positions, now)

    def _record_teammate_deaths(self, positions: list[Position], now: float):
        # 同帧新增的点都是新标记，只刷新在它们之前出现且仍有效的邻居。
        self._teammate_deaths = [death for death in self._teammate_deaths if death.expires_at > now]
        for death in self._teammate_deaths:
            if any(math.dist(death.position, point) <= TEAMMATE_DEATH_RADIUS for point in positions):
                death.expires_at = now + NEARBY_DEATH_SECONDS
        self._teammate_deaths.extend(TeammateDeath(point, now + TEAMMATE_DEATH_SECONDS) for point in positions)
        self._redraw_teammate_deaths()
        self._schedule_teammate_death_expiry(now)

    def _expire_teammate_deaths(self):
        now = monotonic()
        active = [death for death in self._teammate_deaths if death.expires_at > now]
        if len(active) != len(self._teammate_deaths):
            self._teammate_deaths = active
            self._redraw_teammate_deaths()
        self._schedule_teammate_death_expiry(now)

    def _schedule_teammate_death_expiry(self, now: float):
        if self._teammate_deaths:
            deadline = min(death.expires_at for death in self._teammate_deaths)
            self._teammate_death_timer.start(max(1, math.ceil((deadline - now) * 1000)))
        else:
            self._teammate_death_timer.stop()

    def _redraw_teammate_deaths(self):
        for item in self._teammate_death_items:
            self._scene.removeItem(item)
        self._teammate_death_items.clear()

        cross_pen = QPen(QColor("#ff2d2d"), 3.2)
        cross_pen.setCapStyle(Qt.RoundCap)
        cross_outline = QPen(QColor(29, 15, 19, 245), 5.6)
        cross_outline.setCapStyle(Qt.RoundCap)
        digit_outline = QPen(cross_outline.color(), 2.3)
        digit_outline.setJoinStyle(Qt.RoundJoin)
        arm = 10.0
        path = QPainterPath(QPointF(-arm, -arm))
        path.lineTo(arm, arm)
        path.moveTo(-arm, arm)
        path.lineTo(arm, -arm)
        for group in _nearby_death_groups(self._teammate_deaths):
            count = len(group)
            item = self._scene.addPath(path, cross_pen)
            item.setFlag(QGraphicsItem.ItemIgnoresTransformations)
            item.setAcceptedMouseButtons(Qt.NoButton)
            item.setPos(sum(point[0] for point in group) * self._img_w / count,
                        sum(point[1] for point in group) * self._img_h / count)
            item.setZValue(33.5)
            item.setToolTip(tr("队友阵亡 ×{0}", count))
            item.setVisible(not self._aircraft_active and self.settings.teammate_deaths)
            outline = QGraphicsPathItem(path, item)
            outline.setPen(cross_outline)
            outline.setFlag(QGraphicsItem.ItemStacksBehindParent)
            outline.setAcceptedMouseButtons(Qt.NoButton)
            if count > 1:
                label = QGraphicsSimpleTextItem(str(count), item)
                font = _map_label_font()
                label.setFont(font)
                label.setBrush(QBrush(QColor("#f0ede4")))
                label.setAcceptedMouseButtons(Qt.NoButton)
                bounds = label.boundingRect()
                label.setPos(outline.boundingRect().left() - bounds.right() - 4, -bounds.center().y())

                edge = QGraphicsSimpleTextItem(label.text(), label)
                edge.setFont(font)
                edge.setBrush(QBrush(digit_outline.color()))
                edge.setPen(digit_outline)
                edge.setFlag(QGraphicsItem.ItemStacksBehindParent)
                edge.setAcceptedMouseButtons(Qt.NoButton)
            self._teammate_death_items.append(item)

    # ---- hud 事件: 只画"位置可证实"的环 ----
    def mark_my_death(self, label: str = tr("我被击落")) -> bool:
        """由 MainWindow 在 build_feed 判定后调用。

        只有一种击杀值得画在地图上: **我自己被击落** —— 那个位置就是我最后出现的位置, 可证实。
        别人的击杀在遥测里根本没有被击杀者坐标, 画出来就是假情报(而且是刷屏根因), 一律走事件面板。
        """
        if self._last_player_xy is None:
            return False
        px, py = self._last_player_xy
        self._add_kill_marker(px, py, enemy=True, label=label or tr("我被击落"))
        return True

    def _add_kill_marker(self, px: float, py: float, enemy: bool, label: str):
        col = QColor("#ff3b30") if enemy else QColor("#34c759")
        # 圆环 + 斜十字
        r = 10
        ring = self._scene.addEllipse(px - r, py - r, r * 2, r * 2, QPen(col, 2.0), Qt.NoBrush)
        ring.setZValue(34.0)
        pen = QPen(col, 1.8); pen.setCapStyle(Qt.RoundCap)
        c1 = self._scene.addLine(px - r * 0.6, py - r * 0.6, px + r * 0.6, py + r * 0.6, pen)
        c2 = self._scene.addLine(px - r * 0.6, py + r * 0.6, px + r * 0.6, py - r * 0.6, pen)
        c1.setZValue(34.1); c2.setZValue(34.1)
        for item in (ring, c1, c2):
            item.setData(0, "own_deaths")
            item.setVisible(not self._aircraft_active and self.settings.own_deaths)
        ring.setToolTip((tr('敌方击杀 {0}', label)) if enemy else (tr('我方击杀 {0}', label)))
        self._event_items.extend([ring, c1, c2])

    # ---- 对象图元 ----
    def _seg_points(self, o: MapObj):
        sx = (o.sx if o.sx is not None else o.x) * self._img_w
        sy = (o.sy if o.sy is not None else o.y) * self._img_h
        ex = (o.ex if o.ex is not None else (o.x or 0) + 0.03) * self._img_w
        ey = (o.ey if o.ey is not None else (o.y or 0) + 0.03) * self._img_h
        return sx, sy, ex, ey

    def _add_segment(self, o: MapObj) -> QGraphicsLineItem:
        sx, sy, ex, ey = self._seg_points(o)
        col = QColor(o.color or "#999")
        if o.type == "airfield":
            it = make_runway(sx, sy, ex, ey, col)
            if o.icon in ("reload", "field"):
                name = tr("补给机场") if o.icon == "reload" else tr("机场")
                it.setToolTip(name + " · " + tr("跑道长度示意"))
                it.setZValue(9)
            else:
                it.setToolTip(tr("机场"))
            self._scene.addItem(it)
            return it
        pen = QPen(col, 3.5)
        pen.setCapStyle(Qt.RoundCap)
        it = QGraphicsLineItem(sx, sy, ex, ey)
        it.setPen(pen); it.setZValue(5.0)
        self._scene.addItem(it)
        for cx, cy in ((sx, sy), (ex, ey)):
            dot = QGraphicsEllipseItem(cx - 3, cy - 3, 6, 6)
            dot.setBrush(QBrush(col)); dot.setPen(QPen(col))
            dot.setZValue(5.1)
            self._scene.addItem(dot); self._obj_items.append(dot)
        name = tr(OBJ_TYPES.get(o.type, ("对象", ""))[0])
        it.setToolTip(f"[{name}] {o.color}")
        return it

    def _add_spawn(self, o: MapObj, *, large: bool = False):
        if o.x is None:
            return self._add_segment(o)
        px, py = o.x * self._img_w, o.y * self._img_h
        kind = spawn_type(o)
        it = make_spawn_item(o.color or "#999999", kind=kind, large=large)
        it.setPos(px, py)
        it.setZValue(8.0)
        name = tr(OBJ_TYPES.get(kind, ("出生点", ""))[0])
        if self._public_layout:
            name = tr({"assault": "攻击机出生点", "interceptor": "截击机出生点",
                       "heavy": "远程轰炸机出生点", "carrier": "航母起飞"}.get(o.icon, name))
        it.setToolTip(f"[{name}] {o.color}")
        if kind in ("respawn_base_fighter", "respawn_base_bomber"):
            if self._public_layout:
                it.setData(1, it.pos())
            if o.dx or o.dy:
                it.setRotation(o.heading_deg)
            self._air_spawns.append((it, kind, (o.color or "").lower(), it.toolTip()))
        self._scene.addItem(it)
        return it

    def _separate_air_spawns(self):
        """同阵营战斗机和轰炸机起点相距很近。缩小时共用图标，放大后仍在原位。"""
        fighters = []
        if self._public_layout:
            # 保留真实坐标。仅在跑道会被遮挡时向旁边挪开剪影，用细线指向出生点。
            shown = []
            runways = [it.line() for it in self._obj_items if it.data(0) == "airfield"]
            for item, kind, color, tip in self._air_spawns:
                origin = item.data(1)
                item.setPos(origin)
                leader = getattr(item, "_leader", None)
                if leader is not None:
                    leader.hide()
                item.setToolTip(tip)
                threshold = self.px_to_scene(item.boundingRect().width() * .85)
                for other, team in shown:
                    if color == team and (other.data(1)-origin).manhattanLength() < threshold*1.25:
                        other.setToolTip(other.toolTip() + "\n" + tip)
                        item.hide()
                        break
                else:
                    item.show()
                    shown.append((item, color))
                    for line in runways:
                        dx, dy = line.dx(), line.dy()
                        length = max(.001, line.length())
                        offset = origin - line.center()
                        along = (offset.x()*dx + offset.y()*dy)/length
                        across = (offset.x()*dy - offset.y()*dx)/length
                        gap = self.px_to_scene(18)
                        if abs(along) > length/2 + gap or abs(across) >= gap:
                            continue
                        shift = math.copysign(gap, across) - across
                        item.setPos(origin.x()+dy/length*shift, origin.y()-dx/length*shift)
                        if leader is None:
                            pen = QPen(QColor(color), 1.5)
                            pen.setCosmetic(True)
                            leader = item._leader = self._scene.addLine(0, 0, 0, 0, pen)
                            leader.setZValue(7)
                            self._obj_items.append(leader)
                        leader.setLine(origin.x(), origin.y(), item.x(), item.y())
                        leader.show()
                        break
            return
        for item, kind, color, tip in self._air_spawns:
            if kind == "respawn_base_fighter":
                item.setToolTip(tip)
                fighters.append((item, color))
        for item, kind, color, tip in self._air_spawns:
            if kind != "respawn_base_bomber":
                continue
            threshold = self.px_to_scene(item.boundingRect().width())
            for fighter, team in fighters:
                if color and color == team and math.hypot(fighter.x() - item.x(), fighter.y() - item.y()) < threshold:
                    fighter.setToolTip(fighter.toolTip() + "\n" + tip)
                    item.hide()
                    break
            else:
                item.show()

    def _blink_fire_control(self) -> None:
        self._fire_control_red = not self._fire_control_red
        for item in self._fire_control_items:
            item.set_red(self._fire_control_red)

    def clear_fire_control_guides(self) -> None:
        for item in self._fire_control_guides:
            self._scene.removeItem(item)
        self._fire_control_guides.clear()

    def _record_flight_position(self, player: MapObj | None) -> None:
        # 只用连续实时坐标的位移，避免把机头朝向或界面重绘当成航迹。
        previous = self._flight_position
        self._flight_delta = self._flight_position = None
        if player is None or player.type != "aircraft" or player.x is None or player.y is None:
            return
        self._flight_position = (player.x, player.y)
        if previous is not None:
            dx, dy = player.x - previous[0], player.y - previous[1]
            if math.hypot(dx, dy) > 1e-6:
                self._flight_delta = (dx, dy)

    # ---- 距离 / 转向提示 ----
    def _metres_per_pixel(self) -> tuple[float, float] | None:
        """地图 1 像素等于多少米（x、y 各一个系数）。

        格子不一定是正方形：x 用 grid_steps[0]、y 用 grid_steps[1] 各自换算。
        以前两个轴都拿 grid_steps[0]/step[x]，grid_steps[1] 更大的地图上纵向距离会被低估。
        """
        grid = self._fixed_grid
        info = self._radio_info
        steps = getattr(info, "grid_steps", None)
        if (grid is not None and steps and len(steps) >= 2
                and steps[0] > 1e-9 and steps[1] > 1e-9
                and grid.step[0] > 1e-9 and grid.step[1] > 1e-9):
            return steps[0] / grid.step[0], steps[1] / grid.step[1]
        # 备用比例必须用"底图覆盖的世界范围"除底图像素, 不能用 grid_size:
        # grid_size 是有效战区(网格框)大小, 比底图小得多 —— 100 km 底图上 20 km 的
        # 战区会把 10 km 间距算成 2 km。map_min/map_max 才是底图的世界范围。
        geometry = map_geometry(info)
        if geometry is None and info is not None and getattr(info, "valid", False):
            # 有些地图的 map_max.y 比 map_min.y 小(屏幕 Y 轴向下), map_geometry()
            # 要求 height > 0 会判成 None, 这里按绝对值再算一次。
            min_x, min_y = info.map_min
            max_x, max_y = info.map_max
            width, height = abs(max_x - min_x), abs(max_y - min_y)
            if width > 0 and height > 0:
                geometry = (min(min_x, max_x), min(min_y, max_y), width, height)
        if geometry is not None and self._img_w > 0 and self._img_h > 0:
            # 防御: 有些离线数据只填了 grid_size, map_min/map_max 还留着默认的
            # ±2048, 底图范围会比有效战区还小 —— 这种"边界"不可信, 继续往下退。
            size = getattr(info, "grid_size", (0.0, 0.0))
            if geometry[2] + 1e-6 >= size[0] and geometry[3] + 1e-6 >= size[1]:
                return geometry[2] / self._img_w, geometry[3] / self._img_h
        if (grid is not None and grid.metres > 0
                and grid.step[0] > 1e-9 and grid.step[1] > 1e-9):
            # 老数据没有 map_min/map_max: 退回"两格同尺寸", 但至少贴着裁剪网格
            return grid.metres / grid.step[0], grid.metres / grid.step[1]
        size = getattr(info, "grid_size", None)
        if size and size[0] > 0 and size[1] > 0 and self._img_w > 0 and self._img_h > 0:
            return size[0] / self._img_w, size[1] / self._img_h
        return None

    def _distance_m(self, player: MapObj, x: float, y: float) -> float | None:
        scale = self._metres_per_pixel()
        if scale is None or player.x is None or player.y is None:
            return None
        mx, my = scale
        dx = (x - player.x) * self._img_w * mx
        dy = (y - player.y) * self._img_h * my
        return math.hypot(dx, dy)

    @staticmethod
    def _format_distance(metres: float) -> str:
        if metres >= 10000.0:
            return f"{metres / 1000.0:.1f} km"
        if metres >= 1000.0:
            return f"{metres / 1000.0:.2f} km"
        return f"{metres:.0f} m"

    def _course_heading_deg(self) -> float | None:
        """机头/航迹朝向(北=0, 顺时针)。

        优先用逐帧位移(与绿线判定同一口径; 地面停车拿不到就退回罗盘), 最后才用 /map_obj 的 dx,dy。
        """
        delta = self._flight_delta
        if delta is not None:
            dx, dy = self._metre_vector(delta[0] * self._img_w, delta[1] * self._img_h)
            if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                heading = math.degrees(math.atan2(dx, -dy)) % 360.0
                self._heading_cache = (heading, monotonic())
                return heading
        # 悬停/两帧重合时沿用最近 3 秒的航迹朝向，免得角度提示一闪一闪
        cached = self._heading_cache
        if cached is not None and monotonic() - cached[1] <= 3.0:
            return cached[0]
        att = getattr(self.overlay, "_att", None)
        if att is not None and getattr(att, "valid", False):
            return float(att.heading) % 360.0
        obj = self._player_obj
        if obj is not None and (obj.dx or obj.dy):
            dx, dy = self._metre_vector(obj.dx * self._img_w, obj.dy * self._img_h)
            return math.degrees(math.atan2(dx, -dy)) % 360.0
        return None

    def _metre_vector(self, dx: float, dy: float) -> tuple[float, float]:
        """像素位移 → 地图米。格子不是正方形时, 角度必须按真实长宽比算。"""
        scale = self._metres_per_pixel()
        if scale is None:
            return dx, dy
        return dx * scale[0], dy * scale[1]

    def _bearing_deg(self, player: MapObj, x: float, y: float) -> float:
        dx, dy = self._metre_vector((x - player.x) * self._img_w,
                                   (y - player.y) * self._img_h)
        return math.degrees(math.atan2(dx, -dy)) % 360.0

    @staticmethod
    def _turn_offset(target_deg: float, heading_deg: float | None) -> float | None:
        if heading_deg is None:
            return None
        return (target_deg - heading_deg + 180.0) % 360.0 - 180.0

    @staticmethod
    def _format_turn(offset: float | None) -> str:
        if offset is None:
            return ""
        if abs(offset) <= 1.0:
            return tr("已对准")
        side = tr("右") if offset > 0 else tr("左")
        degrees = abs(offset)
        return f"{side} {degrees:.0f}°" if degrees >= 10.0 else f"{side} {degrees:.1f}°"

    def _guide_line(self, start, end, color: str, style=Qt.SolidLine) -> QGraphicsLineItem:
        pen = QPen(QColor(color), 1.5)
        pen.setCosmetic(True)
        pen.setStyle(style)
        line = self._scene.addLine(*start, *end, pen)
        line.setZValue(6.0)
        line.setAcceptedMouseButtons(Qt.NoButton)
        return line

    def _draw_approach(self, player: MapObj, approach, item, guides, *, manual: bool) -> None:
        """游戏 SPI 和中键共用一条进场路线。标记留在原处，距离、偏角跟随当前航点。"""
        threshold, outer = approach
        extension = QLineF(*threshold, *outer)
        if any(line.pen().style() == Qt.DashLine and line.line() == extension
               for line in self._fire_control_guides):
            item.set_info("")  # 同跑道已有 SPI 路线和标签
            return
        position = (player.x * self._img_w, player.y * self._img_h)
        scale = self._metres_per_pixel()
        waypoint = approach_waypoint(position, approach, scale)
        if waypoint is None:
            item.set_info("")
            return
        x, y = waypoint[0] / self._img_w, waypoint[1] / self._img_h
        offset = self._turn_offset(self._bearing_deg(player, x, y), self._course_heading_deg())
        color = "#ffd23f" if manual else "#ff9898"
        if offset is not None and abs(offset) <= 1.0:
            color = "#63e68a"
        direct = self._guide_line(position, waypoint, color)
        axis = self._guide_line(threshold, outer, RUNWAY_GUIDE_COLOR, Qt.DashLine)
        guides.extend((direct, axis))
        if waypoint == outer:
            # 圆环属于延长线，换图、撤标、数据过期时一并移除。
            ring = QGraphicsEllipseItem(-5, -5, 10, 10, axis)
            ring.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
            ring.setPos(*outer)
            ring.setPen(QPen(QColor(RUNWAY_GUIDE_COLOR), 2))
            ring.setBrush(QColor("#112532"))
            ring.setAcceptedMouseButtons(Qt.NoButton)
        parts = [tr("进场点") if waypoint == outer else tr("跑道入口")]
        distance = self._distance_m(player, x, y)
        if distance is not None:
            parts.append(self._format_distance(distance))
        hint = self._format_turn(offset)
        if hint:
            parts.append(hint)
        item.set_info(" · ".join(parts), color, above=outer[1] > threshold[1])

    def _refresh_fire_control_guides(self, objs: list[MapObj]) -> None:
        self.clear_fire_control_guides()
        markers = self._fire_control_items
        if not markers:
            return
        if (self._base is None or self._objs_stale or self._public_layout
                or not getattr(self.overlay, "_online", False)
                or getattr(self.win, "_map_locked", False)):
            for item in markers:
                item.set_info("")
            return
        player = next((o for o in objs if o.is_player and not o.is_segment), None)
        fire_controls = [o for o in objs if is_fire_control(o)]
        if player is None or player.x is None or player.y is None or not fire_controls:
            for item in markers:
                item.set_info("")
            return
        runways = [o for o in objs if o.type == "airfield"]
        width, height = self._img_w, self._img_h
        position = (player.x * width, player.y * height)
        movement = None
        if self._flight_delta is not None:
            dx, dy = self._flight_delta
            movement = (dx * width, dy * height)
        heading = self._course_heading_deg()
        scale = self._metres_per_pixel()
        for target_obj, item in zip(fire_controls, markers):
            target = (target_obj.x * width, target_obj.y * height)
            approach = runway_approach(position, target, runways, width, height,
                                       metres_per_pixel=scale)
            if approach is not None:
                self._draw_approach(player, approach, item, self._fire_control_guides, manual=False)
                continue
            if position == target:
                item.set_info("")
                continue
            aligned = movement is not None and course_aligned(
                self._metre_vector(*movement),
                self._metre_vector(*position),
                self._metre_vector(*target))
            color = "#63e68a" if aligned else "#ff9898"
            self._fire_control_guides.append(self._guide_line(position, target, color))
            parts = []
            distance = self._distance_m(player, target_obj.x, target_obj.y)
            if distance is not None:
                parts.append(self._format_distance(distance))
            offset = self._turn_offset(self._bearing_deg(player, target_obj.x, target_obj.y), heading)
            hint = self._format_turn(offset)
            if hint:
                parts.append(hint)
            item.set_info(" · ".join(parts), color)

    # ---- 轰炸目标(给没有 CCRP 的飞机人工瞄准) ----
    def bomb_target(self) -> tuple[float, float] | None:
        return self._bomb_target

    def set_bomb_target(self, x: float, y: float, attached: bool | None = None) -> None:
        if self.fire.manual_point(x, y, attached):
            return
        self.fire.nav.clear()
        self._place_bomb_target(x, y, attached)

    def _place_bomb_target(self, x, y, attached):
        self._bomb_target = (min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y))))
        if attached is not None:
            self._bomb_attached = bool(attached)
        self.bomb_target_changed.emit(self._bomb_target)
        self._refresh_bomb_target(self._last_objs)

    def attach_bomb_point(self, point: tuple[float, float]) -> None:
        """一键附着：把轰炸目标钉在地图实际的 bombing_point 上。"""
        self.set_bomb_target(point[0], point[1], attached=True)

    def clear_bomb_target(self) -> None:
        self.fire.nav.clear()
        self._remove_bomb_target()

    def _remove_bomb_target(self):
        if self._bomb_target is None and not self._bomb_items:
            return
        self._bomb_target = None
        self._bomb_attached = False
        self._clear_bomb_items()
        self.bomb_target_changed.emit(None)

    def _bombing_points(self, objs: list[MapObj] | None) -> list[MapObj]:
        return [o for o in (objs or [])
                if not o.is_segment and o.x is not None and o.y is not None
                and o.icon != "zone_candidate"
                and ("bombing_point" == (o.type or "").lower()
                     or "bombing_point" == (o.icon or "").lower())]

    def bombing_points(self) -> list[tuple[float, float]]:
        return [(o.x, o.y) for o in self._bombing_points(self._last_objs)]

    def _bomb_guidance_live(self) -> bool:
        return (self._base is not None and self.overlay._online and not self._objs_stale
                and not self._public_layout and not getattr(self.win, "_map_locked", False))

    def _set_bomb_target_at(self, pos, exact=False) -> None:
        if not self._bomb_guidance_live() or not self.viewport().rect().contains(pos):
            return
        if not exact and self._bomb_target is not None and self._bomb_items:
            if (self.mapFromScene(self._bomb_items[0].pos()) - pos).manhattanLength() <= 15:
                self.fire.command("clear")
                return
        scene = self.mapToScene(pos)
        x, y = scene.x() / self._img_w, scene.y() / self._img_h
        if exact:
            self.fire.precise(x, y)
            return
        if self.fire.runway(x, y, RUNWAY_HIT_PX / max(self.transform().m11(), 1e-6)):
            return
        # 只吸附到可见跑道，缩小地图时仍能点中跑道两端。保存投影坐标，缩放不改变命中结果。
        runway = nearest_runway((scene.x(), scene.y()), self._last_objs, self._img_w, self._img_h,
                                hit_radius=RUNWAY_HIT_PX / max(self.transform().m11(), 1e-6))
        if runway is not None:
            px, py = runway[2]
            self.set_bomb_target(px / self._img_w, py / self._img_h, attached=False)
            return
        points = self._bombing_points(self._last_objs)
        if points:
            def gap(o: MapObj) -> float:
                return math.hypot((o.x - x) * self._img_w, (o.y - y) * self._img_h)
            near = min(points, key=gap)
            if gap(near) <= BOMB_POINT_SNAP_PX:      # 点得够近就吸附到轰炸点本身
                self.set_bomb_target(near.x, near.y, attached=True)
                return
        self.set_bomb_target(x, y, attached=False)

    def _clear_bomb_items(self) -> None:
        for item in self._bomb_items:
            self._scene.removeItem(item)
        self._bomb_items.clear()
        for line in self._bomb_guides:
            self._scene.removeItem(line)
        self._bomb_guides.clear()

    def _fall_seconds(self) -> float | None:
        """按高度粗略估算落弹时间（忽略空气阻力，只用垂直分量）。"""
        st = getattr(self.overlay, "_st", None)
        altitude = getattr(st, "altitude_m", None)
        if altitude is None:
            return None
        height = max(float(altitude), 0.0)
        att = getattr(self.overlay, "_att", None)
        vertical = 0.0
        if att is not None and att.valid:
            v = getattr(att, "vario", None)
            if v:
                vertical = float(v)
            elif st is not None and getattr(st, "vy_ms", None) is not None:
                vertical = float(st.vy_ms)   # 无仪表机型(如 F-15EX): 用 /state 的 Vy
        return (vertical + math.sqrt(vertical * vertical + 2.0 * GRAVITY_MS2 * height)) / GRAVITY_MS2

    def _release_countdown_text(self, player: MapObj, x: float, y: float) -> str:
        """距"投放点"还剩几秒 = 到目标的飞行时间 − 落弹时间。

        投放点 = 此时松弹, 炸弹正好落在目标上的位置; 沿着目标方向飞, 剩余距离
        除以**接近速度**(速度在目标方向上的分量), 再减掉落弹时间。
        背向/侧向目标(接近速度≈0)或拿不到速度/高度时不显示。
        """
        st = getattr(self.overlay, "_st", None)
        tas = getattr(st, "tas_kmh", None) if st is not None else None
        fall = self._fall_seconds()
        if tas is None or fall is None:
            return ""
        speed = float(tas) / 3.6
        if speed < 5.0:                     # 地面停着/滑行时没有意义
            return ""
        distance = self._distance_m(player, x, y)
        if distance is None:
            return ""
        closing = speed
        bearing = self._bearing_deg(player, x, y)
        course = self._course_heading_deg()
        if bearing is not None and course is not None:
            diff = math.radians((bearing - course + 180.0) % 360.0 - 180.0)
            closing = speed * math.cos(diff)
        if closing <= 1.0:                  # 背向或横向掠过, 倒计时无意义
            return ""
        remaining = distance / closing - fall
        if remaining > FALL_TIME_CAP_S:
            return ">999 s"
        if remaining >= 0.0:
            return tr("投放 ~{0:.1f} s", remaining)
        return tr("已过投放点 {0:.1f} s", -remaining)

    def _refresh_bomb_target(self, objs: list[MapObj]) -> None:
        for line in self._bomb_guides:
            self._scene.removeItem(line)
        self._bomb_guides.clear()
        if self._bomb_target is None or self._base is None:
            self._clear_bomb_items()
            return
        points = self._bombing_points(objs)
        if self._bomb_attached and points and not self.fire.nav.selected:
            x0, y0 = self._bomb_target
            nearest = min(points, key=lambda o: math.hypot(o.x - x0, o.y - y0))
            if math.hypot(nearest.x - x0, nearest.y - y0) <= 0.03:
                self._bomb_target = (nearest.x, nearest.y)   # 附着: 跟着轰炸点走
        x, y = self._bomb_target
        item = self._bomb_items[0] if self._bomb_items else None
        if item is None:                     # 每帧复用同一个图元, 避免 8Hz 重建造成闪动
            item = BombTargetMarker()
            item.setZValue(43.0)
            self._scene.addItem(item)
            self._bomb_items.append(item)
        width, height = self._img_w, self._img_h
        item.setPos(x * width, y * height)
        item.setToolTip(tr('[轰炸目标] ({0:.3f},{1:.3f})', x, y))
        # 断线/过期帧重绘时不能再把倒计时和引导线画回来: 它们只对实时数据有意义。
        live = self._bomb_guidance_live()
        parts: list[str] = []
        color = "#ffd23f"
        player = next((o for o in objs if o.is_player and not o.is_segment), None)
        if player is not None and player.x is not None and player.y is not None:
            position = (player.x * width, player.y * height)
            target = (x * width, y * height)
            if live and not self._bomb_attached and self.fire.allow_approach():
                approach = runway_approach(position, target, objs, width, height,
                                           metres_per_pixel=self._metres_per_pixel())
                if approach is not None:
                    item.set_time("")
                    self._draw_approach(player, approach, item, self._bomb_guides, manual=True)
                    return
            distance = self._distance_m(player, x, y)
            if distance is not None:
                parts.append(self._format_distance(distance))
            if live:
                offset = self._turn_offset(self._bearing_deg(player, x, y), self._course_heading_deg())
                hint = self._format_turn(offset)
                if hint:
                    parts.append(hint)
            movement = None
            if self._flight_delta is not None:
                dx, dy = self._flight_delta
                movement = (dx * width, dy * height)
            aligned = movement is not None and course_aligned(
                self._metre_vector(*movement),
                self._metre_vector(*position),
                self._metre_vector(*target))
            color = "#63e68a" if (live and aligned) else "#ffd23f"
            if live and position != target:
                self._bomb_guides.append(self._guide_line(position, target, color))
        if self._bomb_attached:
            parts.insert(0, tr("轰炸点"))
        elif self.fire.nav.selected and self.fire.nav.selected[0] == "enemy":
            parts.insert(0, tr("敌方机场"))
        item.set_info(" · ".join(parts), color)
        item.set_time(self._release_countdown_text(player, x, y)
                      if player is not None and live else "")

    def _add_fire_control(self, o: MapObj) -> FireControlMarker:
        item = FireControlMarker(self._fire_control_red)
        item.setPos(o.x * self._img_w, o.y * self._img_h)
        item.setZValue(44.0)
        item.setToolTip(tr('[火控指定点 SPI] ({0:.3f},{1:.3f})', o.x, o.y))
        self._scene.addItem(item)
        self._fire_control_items.append(item)
        if not self._fire_control_timer.isActive():
            self._fire_control_timer.start()
        return item

    def _add_air_target(self, o: MapObj):
        kind = target_kind(o)
        if self._public_layout and o.icon == "zone_candidate":
            item = make_zone_candidate(kind == "bombing_point")
            item.setPos(o.x * self._img_w, o.y * self._img_h)
            item.setZValue(11)
            name = tr("敌方轰炸战区") if kind == "bombing_point" else tr("我方防守战区")
            item.setToolTip(tr("[{0}] 候选位置 · 离线预览", name))
            self._scene.addItem(item)
            return item
        # 明确的轰炸/防守类型决定敌我语义；碉堡保留数据源的阵营颜色。
        color = {"bombing_point": TEAM_COLORS["enemy"], "defending_point": TEAM_COLORS["friend"]}.get(
            kind, o.color or "#999999")
        item = make_target_item(kind, color)
        item.setPos(o.x * self._img_w, o.y * self._img_h)
        item.setZValue(12.0)  # 碉堡周边火炮/防空单位常重合，固定目标保持在普通载具之上。
        name = {"bombing_point": tr("敌方轰炸战区"), "defending_point": tr("我方防守战区"), "pillbox": tr("碉堡")}[kind]
        side = {"enemy": tr("敌方"), "friend": tr("友方"), "player": tr("我方"), "neutral": tr("中立")}[o.side]
        item.setToolTip(f"[{name}] {side} ({o.x:.3f},{o.y:.3f})")
        self._scene.addItem(item)
        return item

    def _add_zone_candidates(self, live_zones) -> None:
        for kind, x, y in self._zone_candidates.inactive(
                self._radio_info, live_zones, self._zone_tracker.ghosts):
            enemy = kind == "bombing_point"
            item = make_zone_candidate(enemy)
            item.setPos(x * self._img_w, y * self._img_h)
            item.setZValue(8)
            name = tr("敌方轰炸战区") if enemy else tr("我方防守战区")
            item.setToolTip(tr("[{0}] 候选位置 · 尚未刷新", name))
            self._scene.addItem(item)
            self._obj_items.append(item)

    def _add_zone_ghosts(self, public_layout: bool, now: float | None = None) -> None:
        """被摧毁战区留在原位的残影 + 刷新倒计时（随本帧对象一起重建）。"""
        self._zone_ghost_labels = []
        ghosts = [] if public_layout else list(self._zone_tracker.ghosts)
        now = monotonic() if now is None else now
        for ghost in ghosts:
            color = TEAM_COLORS["enemy" if ghost.kind == "bombing_point" else "friend"]
            item, label = make_zone_ghost(color)
            place_ghost_label(label, ghost.label(now))
            item.setPos(ghost.x * self._img_w, ghost.y * self._img_h)
            item.setZValue(11.5)
            item.setOpacity(0.55 if self._objs_stale else 1.0)
            name = tr("敌方轰炸战区") if ghost.kind == "bombing_point" else tr("我方防守战区")
            low, high = ghost.window()
            if low == high:
                item.setToolTip(tr(
                    "[{0}] 已摧毁 · 估算 {1} 后补刷。+ 表示已超出估算时间，仍未检测到新战区。"
                    "补刷位置可能改变。", name, countdown_text(high)))
            else:
                item.setToolTip(tr(
                    "[{0}] 后续补刷估算 {1}–{2}。≤ 表示已进入预计时段，+ 表示超时。补刷位置可能改变。",
                    name, countdown_text(low), countdown_text(high)))
            self._scene.addItem(item)
            self._obj_items.append(item)
            self._zone_ghost_labels.append((label, ghost))
        if self._zone_ghost_labels:
            if not self._zone_ghost_timer.isActive():
                self._zone_ghost_timer.start()
        else:
            self._zone_ghost_timer.stop()

    def _tick_zone_ghosts(self) -> None:
        now = monotonic()
        self.expire_zone_ghosts(now)
        for label, ghost in list(self._zone_ghost_labels):
            try:
                place_ghost_label(label, ghost.label(now))
            except RuntimeError:          # C++ 侧已销毁的图元
                pass

    @staticmethod
    def _motion_type(obj: MapObj) -> str:
        return f"{obj.type}/{obj.icon.casefold()}" if obj.type == "ground_model" else obj.type

    def _unit_heading(self, o: MapObj) -> float | None:
        """朝向 = 路径切线。

        优先 `/map_obj` 的 `dx,dy`（真机 184 个对象里只有 3 个非零，地面单位恒为 0），
        否则用**逐帧最近邻配对**的位移（以前按坐标当 key 找轨迹，坐标一变 key 就变，
        所以永远拿不到切线 —— 图元就"一直指向北"）。都没有就不定向，绝不默认朝北。
        """
        h = shapes.heading_deg(o.dx, o.dy)
        if h is not None:
            return h
        if o.x is None:
            return None
        return shapes.motion_deg((o.x, o.y), self._unit_prev, self._motion_type(o), o.side)

    def _add_unit(self, o: MapObj, ground_kind: str | None, heading: float | None) -> QGraphicsItem:
        px, py = o.x * self._img_w, o.y * self._img_h
        if ground_kind:
            item = make_target_item(ground_kind, o.color or "#999999")
            item.setPos(px, py)
            item.setZValue(10.0)
            name = {"artillery": tr("火炮"), "tank_destroyer": tr("坦克歼击车"), "spaa": tr("防空单位"),
                    "sam": tr("防空导弹"), "light_tank": tr("轻型坦克"), "medium_tank": tr("中型坦克"),
                    "heavy_tank": tr("重型坦克"), "ifv": tr("步兵战车"), "wheeled": tr("轮式单位"),
                    "ground_unknown": tr('地面单位 · {0}', o.icon)}[ground_kind]
            side = {"enemy": tr("敌方"), "friend": tr("友方"), "player": tr("我方"), "neutral": tr("中立")}[o.side]
            item.setToolTip(f"[{name}] {side} ({o.x:.3f},{o.y:.3f})")
            self._scene.addItem(item)
            return item
        col = QColor(o.color or "#999")
        length = self.px_to_scene(shapes.unit_len(o.side))     # 屏幕像素恒定
        if o.side == "friend":
            tri = QPolygonF([QPointF(x, y) for x, y in shapes.arrow_dart(length)])
        elif o.type == "aircraft":
            h2 = length / 2.0
            tri = QPolygonF([QPointF(0, -h2), QPointF(h2 * 0.75, h2), QPointF(-h2 * 0.75, h2)])
        else:
            h2 = length / 2.0
            tri = QPolygonF([QPointF(0, -h2), QPointF(h2, 0), QPointF(0, h2), QPointF(-h2, 0)])
        it = QGraphicsPolygonItem(tri)
        it.setBrush(QBrush(col))
        it.setPen(QPen(QColor(0, 0, 0, 160), self.px_to_scene(1.2)))   # 描边也按屏幕像素
        it.setPos(px, py); it.setZValue(10.0)
        if heading is not None:
            it.setRotation(heading)
        name = tr(OBJ_TYPES.get(o.type, ("单位", ""))[0])
        side = {"enemy": tr("敌方"), "friend": tr("友方"), "player": tr("我方"), "neutral": ""}[o.side]
        it.setToolTip(f"[{name}]{side} {o.color} ({o.x:.3f},{o.y:.3f})")
        self._scene.addItem(it)
        return it

    def _add_guard_circle(self, px: float, py: float) -> QGraphicsEllipseItem:
        """以我为中心的警戒圈，半径与「附近队友阵亡」告警判定一致。

        半径是归一化坐标(0.10 ≈ 地图宽度 10%), x/y 分别乘图幅, 保证和 threatwatch 的
        hypot 判定看到的是同一个圈。"""
        rx = self._guard_radius * self._img_w
        ry = self._guard_radius * self._img_h
        pen = QPen(QColor("#ffd60a"), 2.0, Qt.DashLine)
        pen.setCosmetic(True)
        it = QGraphicsEllipseItem(px - rx, py - ry, rx * 2, ry * 2)
        it.setPen(pen)
        it.setBrush(QBrush(QColor(255, 255, 255, 50)))
        it.setZValue(8.5)                          # 单位(10)/占领区(9.5)之下, 不糊住图标
        it.setToolTip(tr('警戒圈: 队友连死告警半径 {0:.2f}(归一化)', self._guard_radius))
        self._scene.addItem(it)
        return it

    def _add_zone(self, o: MapObj) -> list:
        """实心菱形表示已归属，争夺中在菱形内转动扇区。"""
        px, py = o.x * self._img_w, o.y * self._img_h
        # 高倍率下用本地点坐标画整组图元，避免 1.5 场景单位的黑边吞掉字母。
        anchored = self.adaptive.active
        anchor = QPointF(px, py)
        if anchored:
            px = py = 0.
        units = float if anchored else self.px_to_scene
        d = units(shapes.zone_diameter())
        r = d / 2.0
        items: list = []
        team_colors = {**TEAM_COLORS, "player": TEAM_COLORS["friend"]}
        owner = o.zone_owner
        fill_hex = team_colors.get(owner, "#ffffff")
        outline = {"friend": "#b9caff", "enemy": "#ffc1bb"}.get(owner, "#101010")
        status = tr({"friend": "我方已占领", "enemy": "敌方已占领"}.get(owner, "未占领"))
        if o.zone_contested:
            fill_hex = "#24303c"
            outline = "#eef2f6"
            status = tr("争夺中 · 进度未知")
        tip = tr('[占领点 {0}] {1}', o.zone_label or o.zone_id, status)
        diamond = QGraphicsPolygonItem(QPolygonF([
            QPointF(px, py - r), QPointF(px + r, py),
            QPointF(px, py + r), QPointF(px - r, py)]))
        diamond.setBrush(QBrush(QColor(fill_hex)))
        neutral = owner == "neutral" and not o.zone_contested
        stroke_width = max(1.5, units(2.0)) if neutral else units(1.5)
        pen = QPen(QColor(outline), stroke_width)
        if o.zone_contested:
            pen.setDashPattern([2.8, 1.6])
        diamond.setPen(pen)
        diamond.setZValue(9.5)
        diamond.setToolTip(tip)
        self._scene.addItem(diamond); items.append(diamond)
        if o.zone_contested:
            inner = r - units(2.5)
            clip = QPainterPath(QPointF(px, py - inner))
            clip.lineTo(px + inner, py)
            clip.lineTo(px, py + inner)
            clip.lineTo(px - inner, py)
            clip.closeSubpath()
            sweep = QGraphicsPathItem()
            sweep.setBrush(QColor(team_colors.get(o.side, "#d9e3ee")))
            sweep.setPen(QPen(Qt.PenStyle.NoPen))
            sweep.setZValue(9.55)
            sweep.setToolTip(tip)
            bounds = QRectF(px - r, py - r, d, d)
            self._zone_sweeps.append((sweep, clip, bounds))
            self._scene.addItem(sweep)
            items.append(sweep)
        label = o.zone_label or (chr(ord("A") + o.zone_id) if o.zone_id >= 0 else "")
        if label:
            txt = QGraphicsSimpleTextItem(label)
            f = txt.font()
            # 字号按屏幕像素换算为场景单位，保持缩放时的可读性。
            f.setPixelSize(max(1, int(round(units(shapes.ZONE_LABEL_PX)))))
            f.setBold(True)
            txt.setFont(f)
            txt.setBrush(QBrush(QColor("#101010" if neutral else "#ffffff")))
            txt.setZValue(9.6)
            txt.setToolTip(tip)
            br = txt.boundingRect()
            txt.setPos(px - br.width() / 2.0, py - br.height() / 2.0)
            self._scene.addItem(txt); items.append(txt)
        if anchored:
            for item in items:
                offset = item.pos()
                item.setTransform(QTransform.fromTranslate(offset.x(), offset.y()))
                item.setPos(anchor)
                item.setFlag(QGraphicsItem.ItemIgnoresTransformations)
        return items

    def _animate_zone_sweeps(self) -> None:
        # 8111 只提供 blink。固定宽度的扇区表示正在争夺，不随时间填满。
        # Qt 的正角度是逆时针，单调时钟让重绘后的扇区延续同一相位。
        angle = 90.0 + (monotonic() % 1.8) * 200.0
        for item, clip, bounds in self._zone_sweeps:
            sector = QPainterPath(bounds.center())
            sector.arcTo(bounds, angle, 90.0)
            sector.closeSubpath()
            item.setPath(clip.intersected(sector))

    def _add_player(self, o: MapObj) -> QGraphicsPolygonItem:
        px, py = o.x * self._img_w, o.y * self._img_h
        units = float if self.adaptive.active else self.px_to_scene
        size = units(shapes.player_len())
        tri = QPolygonF([QPointF(0, -size / 2), QPointF(size * 0.30, size / 2), QPointF(-size * 0.30, size / 2)])
        it = QGraphicsPolygonItem(tri)
        it.setBrush(QBrush(QColor("#ffffff")))
        it.setPen(QPen(QColor("#111111"), units(2.0)))
        if self.adaptive.active:
            it.setFlag(QGraphicsItem.ItemIgnoresTransformations)
        it.setPos(px, py); it.setZValue(PLAYER_LAYER)
        heading = shapes.heading_deg(o.dx, o.dy)
        if heading is None and self._last_player_xy is not None:
            heading = shapes.tangent_deg(self._last_player_xy, (px, py))
        if heading is not None:
            it.setRotation(heading)
        it.setToolTip(tr('[玩家] {0} ({1:.3f},{2:.3f})', o.color, o.x, o.y))
        self._scene.addItem(it)
        return it

    # ---- 清理 ----
    def clear_trail(self):
        self._tracks.clear()
        self._redraw_player_trail()
        self._teammate_positions.clear()
        self._teammate_icon_losses.reset()
        self._teammate_death_matcher.reset()
        self._teammate_frame_at = None
        self._teammate_segments.clear()
        self._teammate_aircraft_segments.clear()
        self._trail_timer.stop()
        self._redraw_teammate_trail()
        self._teammate_deaths.clear()
        self._teammate_death_timer.stop()
        self._redraw_teammate_deaths()
        # 清事件标记(死亡/击杀)
        for it in self._event_items:
            self._scene.removeItem(it)
        self._event_items.clear()

    def on_reconnect(self):
        """重连或场景切换时清除轨迹与事件标记, 避重生直线。"""
        self.adaptive.clear()
        self.set_task_crop(None)
        self.clear_trail()
        self._last_player_xy = None
        # 换图/重连: 上一张图的对象不能留在新图上(新图的位置全变了), 等下一帧重新画
        self.clear_objects()

    # ---- 标点布局 ----
    def start_selection_blink(self):
        if not self._selection_timer.isActive():
            self._selection_dim = True
            self._selection_timer.start()

    def _blink_selected_markers(self):
        selected = [item for item in self._scene.selectedItems() if isinstance(item, MarkerItem)]
        if not selected:
            self._selection_timer.stop()
            return
        self._selection_dim = not self._selection_dim
        for item in selected:
            item.update()

    def refresh_sniper_focus(self, *, relayout=False):
        editing = isinstance(self._area_editor, SectorEditor)
        if not self._sniper_sites and not editing:
            self._focused_site = None
            return
        key = self._area_editor.marker.id if editing else self._hover_site
        if not key:
            selected = self._scene.selectedItems()
            if len(selected) == 1 and isinstance(selected[0], MarkerItem):
                key = selected[0].marker.id
            elif len(selected) == 1 and isinstance(selected[0], AreaItem):
                key = next((mid for mid, area in self._sniper_sites.items()
                            if area.id == selected[0].area.id), None)
        if not editing and key not in self._sniper_sites:
            key = None
        if key == self._focused_site and not relayout:
            return
        self._focused_site = key
        for mid, area in self._sniper_sites.items():
            dim = key is not None and key != mid
            item = self._marker_items.get(mid)
            if item is not None:
                item.setOpacity(.32 if dim else 1.)
            fan = self._area_items.get(area.id)
            if fan is not None:
                fan.setVisible(not dim and not editing)
                layout_fan(fan, self._img_w, self._img_h, self._zoom, expanded=mid == key)

    def _update_sniper_sites(self):
        previous = self._sniper_sites
        self._sniper_sites = linked_sectors(self._scheme)
        if self._hover_site not in self._sniper_sites:
            self._hover_site = None
        self._focused_site = None
        for mid, area in previous.items():
            if mid not in self._sniper_sites:
                old = self._area_items.get(area.id)
                if old is not None:
                    old.setScale(1.)
                    old.show()
        for mid, item in self._marker_items.items():
            if mid in previous or mid in self._sniper_sites:
                item.setOpacity(1.)
                item.setAcceptHoverEvents(mid in self._sniper_sites)
            item.setToolTip(item._tip())
        self.refresh_sniper_focus(relayout=True)

    def _relayout_markers(self):
        for m_item in self._marker_items.values():
            x = m_item.marker.cx * self._img_w
            y = m_item.marker.cy * self._img_h
            s = m_item.scale()                    # 图元带 scale, 居中偏移要跟着缩放
            m_item.setPos(QPointF(x, y) - m_item.boundingRect().center() * s)
        self._redraw_paths()
        if self._sniper_sites:
            self.refresh_sniper_focus(relayout=True)

    def make_marker_pixmap(self, type_: str, *, outline: bool = False) -> QPixmap:
        """地图标点图标(**固定高清源**, 绘制见 marker_icons.py)。

        尺寸**不靠重建 pixmap**, 而是"高清源 + 图元 scale":
          * pixmap 一律画 64px(够清楚);
          * 屏幕尺寸 = clamp(50 × zoom, 14, 24) px，限制标点在缩放时的大小；
          * 由 `_apply_marker_scale()` 把 `目标屏幕 ÷ zoom ÷ 64` 设为图元 scale。
        为什么不用"重建不同尺寸的 pixmap": pixmap 边长只能取整, ×6 时目标场景尺寸仅 4px,
        取整/下限会让屏幕尺寸严重跑偏(实测飙到 54px); scale 是浮点变换, 精确且不用删建图元。
        """
        from .marker_icons import marker_pixmap
        return marker_pixmap(type_, 64, outline=outline)

    def refresh_spawn_fade(self) -> None:
        """本人图标靠近出生点剪影时把剪影调淡，露出下面的地图。

        距离按屏幕像素算，渐变与标点淡化共用 `_annotation_opacity`；非实时帧在 0.55 的基础上再乘。
        """
        self._separate_air_spawns()
        base = 0.55 if self._objs_stale else 1.0
        player = self._player_obj
        near = (player is not None and player.x is not None and player.y is not None)
        px = player.x * self._img_w if near else 0.0
        py = player.y * self._img_h if near else 0.0
        inner = self.px_to_scene(SPAWN_FADE_INNER_PX)
        outer = self.px_to_scene(SPAWN_FADE_OUTER_PX)
        for it in self._obj_items:
            try:
                if it.data(0) != "spawn":
                    continue
                fade = 1.0
                if near:
                    pos = it.pos()
                    distance = math.hypot(pos.x() - px, pos.y() - py)
                    fade = max(SPAWN_FADE_MIN, _annotation_opacity(distance, inner, outer))
                it.setOpacity(round(base * fade, 3))
            except RuntimeError:          # C++ 侧已销毁的图元
                pass

    def refresh_annotation_proximity(self) -> None:
        player = self._player_obj
        if (player is None or self._objs_stale or self._public_layout
                or getattr(self.win, "_map_locked", False)):
            for item in self._marker_items.values():
                item.set_fill_opacity(1.0)
            for item in self._path_items:
                item.set_fill_opacity(1.0)
            self._area_boundaries.show_boundaries(QRectF(), ())
            return

        x, y = player.x * self._img_w, player.y * self._img_h
        pos = QPointF(x, y)
        inner = self.px_to_scene(ANNOTATION_OUTLINE_PX)
        outer = self.px_to_scene(ANNOTATION_FADE_PX)
        for item in self._marker_items.values():
            dx = x - item.marker.cx * self._img_w
            dy = y - item.marker.cy * self._img_h
            item.set_fill_opacity(_annotation_opacity(math.hypot(dx, dy), inner, outer))
        for item in self._path_items:
            distance = item.distance_to(pos, max_distance=outer)
            item.set_fill_opacity(_annotation_opacity(distance, inner, outer))

        radius = self.px_to_scene(shapes.player_len() / 2 + 3.0)
        rect = QRectF(x - radius, y - radius, 2 * radius, 2 * radius)
        areas = chain(self._area_items.values(), self._spawn_area_items)
        self._area_boundaries.show_boundaries(rect, (item for item in areas if item.isVisible() and item.scale() == 1 and item.boundary_near(rect)))

    def _marker_screen_px(self) -> float:
        """标点当前应有的**屏幕**像素尺寸: 随缩放, 14~24px 封底封顶。"""
        z = float(getattr(self, "_zoom", 1.0) or 1.0)
        return max(14.0, min(24.0, 50.0 * z))

    def _apply_marker_scale(self) -> None:
        """按当前缩放给每个标点设图元 scale(= 目标屏幕尺寸 ÷ zoom ÷ 源像素)。"""
        if not self._marker_items:
            return
        z = max(float(getattr(self, "_zoom", 1.0) or 1.0), 1e-6)
        s = self._marker_screen_px() / z / 64.0
        # 不做"值没变就跳过": 图元可能刚被 _rebuild_markers 重建过(那时 scale 还是 1),
        # 一跳过就会让新点以原始 64px 显示(实测过这个坑)。setScale 很便宜, 每次设就是了。
        for it in self._marker_items.values():
            it.setScale(s)
        self._relayout_markers()

    def _rebuild_marker_sizes(self) -> None:
        """缩放流程的统一入口(名字保持, 调用点都在 _zoom 变化处)。"""
        self._apply_marker_scale()
        self._draw_references()
        self.refresh_spawn_fade()          # 淡化阈值按屏幕像素算, 缩放后重算

    # ---- 方案 ----
    def set_scheme(self, scheme: Scheme | None):
        self.cancel_area_edit()
        self.cancel_connect()
        self._select_origin = None
        self._band.hide()
        self._quick_press = None
        self._editor_press = False
        last_type = scheme.markers[-1].type if scheme and scheme.markers else None
        if last_type == "intense":
            last_type = "engage"
        self._last_marker_type = last_type if last_type in MARKER_TYPES and last_type not in HIDDEN_TYPES else None
        self._scene.clearSelection()
        self._scheme = scheme
        self._rebuild_markers()
        self._rebuild_areas()
        self.interaction_changed.emit()

    def _rebuild_markers(self):
        self._hover_site = None
        self._sniper_sites = {}
        self._focused_site = None
        selected = {it.marker.id for it in self._scene.selectedItems() if isinstance(it, MarkerItem)}
        for it in list(self._marker_items.values()):
            self._scene.removeItem(it)
        self._marker_items.clear()
        for pit in self._path_items:
            self._scene.removeItem(pit)
        self._path_items.clear()
        if not self._scheme:
            self._relayout_markers()
            return
        for m in self._scheme.markers:
            it = MarkerItem(m, self)
            self._scene.addItem(it)
            self._marker_items[m.id] = it
            it.setSelected(m.id in selected)
        self._apply_marker_scale()        # 新图元的 scale 默认是 1, 先套上当前尺寸再定位
        self._relayout_markers()
        self._update_sniper_sites()

    def current_scheme(self) -> Scheme | None:
        return self._scheme

    def set_spawn_areas(self, areas, bounds=None):
        bounds = task_crop_bounds(bounds) if areas else None
        if areas == self._spawn_areas and bounds == self._spawn_bounds:
            return
        self._spawn_areas = areas
        self._spawn_bounds = bounds
        for item in self._spawn_area_items:
            self._scene.removeItem(item)
        self._spawn_area_items = spawn_area_items(areas, self._img_w, self._img_h, bounds)
        for item in self._spawn_area_items:
            self._scene.addItem(item)
        self.refresh_annotation_proximity()

    def _rebuild_areas(self):
        for item in self._area_items.values():
            self._scene.removeItem(item)
        self._area_items.clear()
        if self._scheme:
            for area in self._scheme.areas:
                item = AreaItem(area, self._img_w, self._img_h, selectable=True)
                self._scene.addItem(item)
                self._area_items[area.id] = item
        self._update_sniper_sites()
        self.refresh_annotation_proximity()

    def area_creation_menu(self, parent):
        menu = AimMenu(tr("绘制区域"), parent)
        scene, scheme = self._scene_name, self._scheme
        task = getattr(self.win, "_task", None)
        menu.setEnabled(self._base is not None and (scene is not None or scheme is not None))

        def draw(kind, mode):
            # 菜单和新建方案对话框打开期间，游戏可能自动切换地图或任务。
            if (self._scene_name != scene or self._scheme is not scheme
                    or getattr(self.win, "_task", None) is not task or self._base is None):
                return
            if scheme is None:
                self.win._new_scheme()
                if (self._scheme is None or self._scene_name != scene
                        or getattr(self.win, "_task", None) is not task):
                    return
            self.start_area_edit(kind, mode)

        for kind, label in AREA_TYPES.items():
            shapes_menu = menu.add_submenu(tr(label))
            for mode, shape_label in AREA_DRAW_MODES:
                shapes_menu.addAction(tr(shape_label), lambda k=kind, m=mode: draw(k, m))
        return menu

    def add_sector_actions(self, menu, marker):
        existing = self._sniper_sites.get(marker.id)
        title = tr("调整狙击扇形…") if existing else tr("绘制狙击扇形…")
        menu.addAction(title, lambda: self.start_sector_edit(marker))
        if existing:
            menu.addAction(tr("删除狙击扇形"), lambda: self._save_area_change(existing, None))

    def start_sector_edit(self, marker):
        item = self._marker_items.get(marker.id)
        if (self._scheme is None or self._base is None or marker.type != 'sniper'
                or not item or item.marker is not marker):
            return
        existing = self._sniper_sites.get(marker.id)
        if not existing and len(self._scheme.areas) >= MAX_AREAS:
            self._hint(tr('每套方案最多保存 {0} 个区域', MAX_AREAS), 4000)
            return
        self.end_editing()
        self._quick_press = self._drag_anchor = self._hover_site = None
        self._scene.clearSelection()
        item.setSelected(True)
        self._area_editor = SectorEditor(self, marker, existing)
        self.refresh_sniper_focus(relayout=True)
        self.interaction_changed.emit()

    def start_area_edit(self, kind, mode, existing=None):
        if self._scheme is None or self._base is None:
            return
        if existing is not None and not any(area is existing for area in self._scheme.areas):
            return
        if existing is None and len(self._scheme.areas) >= MAX_AREAS:
            self._hint(tr('每套方案最多保存 {0} 个区域', MAX_AREAS), 4000)
            return
        self.end_editing()
        self._quick_press = None
        self._drag_anchor = None
        self._area_editor = AreaEditor(self, kind, mode, existing)
        self.interaction_changed.emit()

    def cancel_area_edit(self):
        if self._area_editor:
            editor, self._area_editor = self._area_editor, None
            editor.close()
            if isinstance(editor, SectorEditor):
                self._hover_site = None
                self.refresh_sniper_focus(relayout=True)
            self._hint(tr("已取消区域绘制"), 3000)
            self.interaction_changed.emit()

    def add_area_actions(self, menu, area):
        owner = next((mid for mid, fan in self._sniper_sites.items() if area is fan), None)
        if owner in self._marker_items:
            self.add_sector_actions(menu, self._marker_items[owner].marker)
            return
        types = menu.add_submenu(tr("更改区域类型"))
        for kind, label in AREA_TYPES.items():
            action = types.addAction(tr(label), lambda k=kind: self._change_area_type(area, k))
            action.setEnabled(kind != area.type)
        shapes_menu = menu.add_submenu(tr("重画边界"))
        for mode, label in AREA_DRAW_MODES:
            shapes_menu.addAction(tr(label), lambda m=mode: self.start_area_edit(area.type, m, area))
        menu.addAction(tr("删除区域"), lambda: self._save_area_change(area, None))

    def _change_area_type(self, area, kind):
        self._save_area_change(area, Area.new(kind, area.shape, area.geometry, area_id=area.id))

    def _save_area_change(self, old, new):
        scheme = self._scheme
        if scheme is None:
            return False
        previous = scheme.areas
        updated = previous.copy()
        if old is None:
            updated.append(new)
        else:
            index = next((i for i, area in enumerate(previous) if area is old), None)
            if index is None:
                return False
            updated[index:index + 1] = [new] if new is not None else []
        scheme.areas = updated
        if not self.win.persist_schemes():
            scheme.areas = previous
            return False
        if self._scheme is scheme:
            self._rebuild_areas()
            if new is not None:
                self._scene.clearSelection()
                self._area_items[new.id].setSelected(True)
        return True

    def _redraw_paths(self):
        selected = {id(item._link) for item in self._path_items if item.isSelected()}
        for pit in self._path_items:
            self._scene.removeItem(pit)
        self._path_items.clear()
        if not self._scheme:
            return
        for pl, reverse in visible_link_pairs(self._scheme.paths):
            a = self._marker_items.get(pl.from_id)
            b = self._marker_items.get(pl.to_id)
            if not a or not b:
                continue
            line = SchemePathItem(pl, a.sceneBoundingRect().center(), b.sceneBoundingRect().center(),
                                  a.marker.type, b.marker.type, reverse)
            line.layout(self._zoom, self._marker_screen_px() / 2)
            line.setZValue(15.0)
            line.setFlag(QGraphicsItem.ItemIsSelectable, True)
            self._scene.addItem(line)
            self._path_items.append(line)
            line.setSelected(id(pl) in selected or (reverse is not None and id(reverse) in selected))
        self.refresh_annotation_proximity()

    # ---- 右键交互 ----
    def _ctx(self, pos):
        if self._area_editor:
            return
        menu = self._marker_menu(pos)
        # A shortcut can reach the focused map while the pointer is over the popup.
        self._menu_position = pos
        try:
            viewport = self.viewport()
            bounds = QRect(viewport.mapToGlobal(viewport.rect().topLeft()), viewport.size())
            menu.exec_in_bounds(viewport.mapToGlobal(pos), bounds)
        finally:
            self._menu_position = None
            menu.deleteLater()

    def _editable_annotation(self, it):
        return (isinstance(it, (MarkerItem, AreaItem)) and it.parentItem() is None
                and bool(it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable))

    def _annotation_at(self, pos, annotations):
        for item in annotations:
            if isinstance(item, MarkerItem):
                return item
        point = self.mapToScene(pos)
        distance, line = min(((item.distance_to(point), item) for item in reversed(self._path_items)),
                             default=(math.inf, None), key=lambda hit: hit[0])
        if distance * self.transform().m11() <= SCHEME_LINK_HIT_RADIUS_PX:
            return line
        return annotations[0] if annotations else None

    def selected_annotations(self):
        if self._scheme is None:
            return None
        selected = self._scene.selectedItems()
        mids = {i.marker.id for i in selected if isinstance(i, MarkerItem)}
        aids = {i.area.id for i in selected if isinstance(i, AreaItem)}
        aids.update(self._sniper_sites[mid].id for mid in mids if mid in self._sniper_sites)
        return scheme_edit.selection(self._scheme, mids, aids)

    def delete_selected_annotations(self):
        scheme = self._scheme
        if scheme is None or self._area_editor or self._connect_from:
            return
        selection = self._scene.selectedItems()
        markers = {item.marker.id for item in selection if isinstance(item, MarkerItem)}
        areas = {item.area.id for item in selection if isinstance(item, AreaItem)}
        areas.update(self._sniper_sites[mid].id for mid in markers if mid in self._sniper_sites)
        links = set()
        for item in selection:
            if isinstance(item, SchemePathItem):
                links.add(id(item._link))
                if item.reverse_item is not None:
                    links.add(id(item.reverse_item._link))
        if not (markers or areas or links):
            return

        previous = scheme.markers, scheme.areas, scheme.paths
        scheme.markers = [marker for marker in scheme.markers if marker.id not in markers]
        scheme.areas = [area for area in scheme.areas if area.id not in areas]
        scheme.paths = [link for link in scheme.paths if id(link) not in links
                        and link.from_id not in markers and link.to_id not in markers]
        if not self.win.persist_schemes():
            scheme.markers, scheme.areas, scheme.paths = previous
            return
        if markers:
            self._rebuild_markers()
        elif links:
            self._redraw_paths()
        if areas:
            self._rebuild_areas()

    def copy_annotations(self):
        group = self.selected_annotations()
        if group and (group.markers or group.areas):
            self._clipboard = group

    def _can_paste_annotations(self):
        return self._scheme is not None and self._clipboard is not None and self._clipboard.scene == self._scheme.scene

    def _annotation_destination(self, pos):
        if pos is None:
            pos = self._menu_position
        if pos is None:
            pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(pos):
            point = self.mapToScene(pos)
            if 0 <= point.x() <= self._img_w and 0 <= point.y() <= self._img_h:
                return point.x() / self._img_w, point.y() / self._img_h
        self._hint(tr("请将鼠标移到地图上的目标位置"), 3000)
        return None

    def paste_annotations(self, pos=None, *, in_place=False):
        if self._area_editor or not self._can_paste_annotations():
            return
        position = None if in_place else self._annotation_destination(pos)
        if in_place or position is not None:
            self.apply_group(self._scheme, self._clipboard, position)

    def move_selected_annotations(self, pos=None):
        if self._area_editor:
            return
        group = self.selected_annotations()
        if group and (group.markers or group.areas):
            position = self._annotation_destination(pos)
            if position is not None:
                self.apply_group(self._scheme, group, position, move=True)

    def apply_group(self, target, group, position=None, *, move=False):
        previous = target.markers[:], target.areas[:], target.paths[:]
        try:
            markers, areas = scheme_edit.transfer(target, group, position, move=move)
        except ValueError as exc:
            QMessageBox.warning(self, tr("标注编辑"), str(exc))
            return
        if self.win.persist_schemes() is False:
            target.markers, target.areas, target.paths = previous
            return
        if target is self._scheme:
            self.set_scheme(target)
            with QSignalBlocker(self._scene):
                for key in markers:
                    self._marker_items[key].setSelected(True)
                for key in areas:
                    self._area_items[key].setSelected(True)
            self._scene.selectionChanged.emit()

    def set_references(self, schemes):
        self._references = schemes
        self._draw_references()

    def _draw_references(self):
        if self._reference_group is not None:
            self._scene.removeItem(self._reference_group)
            self._reference_group = None
        if not self._references:
            return
        group = QGraphicsItemGroup()
        group.setOpacity(.55)
        group.setZValue(.8)
        group.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._scene.addItem(group)
        self._reference_group = group
        scale = self._marker_screen_px() / max(self._zoom, 1e-6) / 64
        for scheme in self._references:
            points = {m.id: QPointF(m.cx * self._img_w, m.cy * self._img_h) for m in scheme.markers}
            types = {m.id: m.type for m in scheme.markers}
            fans = {area.id for area in linked_sectors(scheme).values()}
            for area in scheme.areas:
                item = AreaItem(area, self._img_w, self._img_h)
                if area.id in fans:
                    layout_fan(item, self._img_w, self._img_h, self._zoom)
                item.setParentItem(group)
            for link, reverse in visible_link_pairs(scheme.paths):
                a, b = link.from_id, link.to_id
                if a in points and b in points:
                    line = SchemePathItem(link, points[a], points[b], types[a], types[b], reverse)
                    line.setParentItem(group)
                    line.setZValue(2)
                    line.layout(self._zoom, self._marker_screen_px() / 2)
            for m in scheme.markers:
                item = QGraphicsPixmapItem(self.make_marker_pixmap(m.type), group)
                item.setOffset(-32, -32)
                item.setScale(scale)
                item.setPos(points[m.id])
                item.setZValue(3)

    def _marker_menu(self, pos) -> AimMenu:
        annotations = [it for it in self.items(pos) if self._editable_annotation(it)]
        item = self._annotation_at(pos, annotations)
        gpos = self.mapToScene(pos)
        menu = AimMenu(self)
        hits = [hit for hit in annotations if isinstance(hit, AreaItem)]
        selected = self.selected_annotations()
        if isinstance(item, MarkerItem) and not item.isSelected() and not (selected.markers or selected.areas):
            item.setSelected(True)
            selected = self.selected_annotations()
        link = getattr(item, "_link", None) if item is not None else None
        if link is not None:
            # 右键点击连线时提供删除操作。
            def _nm(mid: str) -> str:
                it = self._marker_items.get(mid)
                if it is None:
                    return "?"
                m = it.marker
                return m.label or tr(MARKER_TYPES.get(m.type, ("自定义", "", ""))[0])
            _del = QAction(tr('删除这条连线（{0} → {1}）', _nm(link.from_id), _nm(link.to_id)), menu)
            _del.triggered.connect(lambda: self._delete_path(link))
            menu.addAction(_del)
            reverse_item = getattr(item, "reverse_item", None)
            if reverse_item is not None:
                reverse = reverse_item._link
                menu.addAction(tr('删除这条连线（{0} → {1}）', _nm(reverse.from_id), _nm(reverse.to_id)),
                               lambda: self._delete_path(reverse))
                menu.addAction(tr("删除双向连线"), lambda: self._delete_path(link, reverse))
            menu.addSeparator()
        if isinstance(item, MarkerItem):
            _edit = QAction(tr("编辑标点..."), menu); _edit.triggered.connect(lambda: self._edit_clicked_marker(item))
            menu.addAction(_edit)
            if item.marker.type == 'sniper':
                self.add_sector_actions(menu, item.marker)
            _del = QAction(tr("删除标点"), menu); _del.triggered.connect(lambda: self._delete_markeritem(item))
            menu.addAction(_del)
            # 连线改成**点选目标点**(原来弹一串"点1 (a1b2c3)"根本认不出谁是谁)
            _conn = QAction(tr("从这里连线 → 点选目标点"), menu)
            _conn.triggered.connect(lambda: self.start_connect(item))
            menu.addAction(_conn)
            _conn2 = QAction(tr("从这里连线（用列表选…）"), menu)
            _conn2.triggered.connect(lambda: self._start_connect(item))
            menu.addAction(_conn2)
        else:
            add = menu.add_submenu(tr("添加标点"))
            for key, name in MARKER_TYPE_CHOICES:
                act = QAction(tr(name), add)
                act.triggered.connect(lambda _=False, k=key: self._add_marker_at(gpos, k))
                add.addAction(act)
        menu.addMenu(self.area_creation_menu(menu))
        for hit in hits:
            if isinstance(item, MarkerItem) and hit.area is self._sniper_sites.get(item.marker.id):
                continue
            number = self._scheme.areas.index(hit.area) + 1
            self.add_area_actions(menu.add_submenu(f"{tr(AREA_TYPES[hit.area.type])} {number}"), hit.area)
        self._add_clipboard_actions(menu, selected, pos)
        return menu

    def _add_clipboard_actions(self, menu, selected, pos):
        has_selection = selected and (selected.markers or selected.areas)
        can_paste = self._can_paste_annotations()
        if not (has_selection or can_paste):
            return

        def add_shortcut_action(text, callback, shortcut):
            action = menu.addAction(text, callback)
            action.setShortcut(QKeySequence(shortcut))
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            action.setShortcutVisibleInContextMenu(True)

        menu.addSeparator()
        if has_selection:
            add_shortcut_action(tr("复制"), self.copy_annotations, "Ctrl+C")
        if can_paste:
            add_shortcut_action(tr("原位粘贴"), lambda: self.paste_annotations(in_place=True), "Ctrl+Shift+V")
            add_shortcut_action(tr("粘贴到此"), lambda: self.paste_annotations(pos), "Ctrl+V")
        if has_selection:
            add_shortcut_action(tr("移到此"), lambda: self.move_selected_annotations(pos), "Ctrl+X")

    def _refresh_death_marker_visibility(self):
        if not self.settings.teammate_deaths:
            self._teammate_icon_losses.reset()
            self._teammate_death_matcher.reset()
        visible = not self._aircraft_active
        for item in self._teammate_death_items:
            item.setVisible(visible and self.settings.teammate_deaths)
        for item in self._event_items:
            item.setVisible(visible and self.settings.own_deaths)

    def refresh_display(self):
        """开关改变后立即重绘，不依赖后续游戏帧。"""
        for item in self._player_trail_items:
            item.setVisible(self.settings.player_trail)
        for item in self._teammate_trail_items:
            item.setVisible(self.settings.teammate_trails)
        self._refresh_death_marker_visibility()
        if self._last_objs:
            self.set_map_objects(self._last_objs, record_tracks=False, stale=self._objs_stale,
                                 public_layout=self._public_layout)

    def overlay_items(self) -> set[str]:
        """当前开着的叠加项(主窗口拿它持久化)。"""
        return {str(x) for x in self.overlay.items}

    def set_overlay_items(self, keys) -> None:
        """按存下来的开关恢复叠加项(认不出的键直接丢掉, 不炸)。"""
        self.overlay.items = {str(k) for k in (keys or ()) if str(k) in ITEM_LABELS}
        self.overlay.update()

    def _toggle_overlay(self, item: str) -> None:
        self.overlay.toggle(item)
        self.overlay.update()
        self.overlay_items_changed.emit()      # 主窗口收到后写进 ui_state.json

    def _add_marker_at(self, scene_pos, type_: str):
        if not self._scheme:
            QMessageBox.information(self, tr("提示"), tr("请先在右侧「标点方案」面板中新建方案。"))
            return
        cx = max(0.0, min(1.0, scene_pos.x() / self._img_w))
        cy = max(0.0, min(1.0, scene_pos.y() / self._img_h))
        name, _, _ = MARKER_TYPES.get(type_, (tr("自定义"), "#888", "dot"))
        label, ok = QInputDialog.getText(self, tr("标点标签"), tr('为 {0} 设置标签(可留空):', tr(name)))
        if not ok:
            return
        self._scheme.markers.append(Marker.new(type_, cx, cy, label))
        self._last_marker_type = type_
        self._rebuild_markers()
        self.win.persist_schemes()

    # ---- 快捷标点 ----
    def _hint(self, text: str, timeout: int = 0) -> None:
        win = getattr(self, "win", None)
        if win is not None and hasattr(win, "statusBar"):
            win.statusBar().showMessage(text, timeout)

    def quick_marker(self, viewport_pos) -> None:
        """Shift 点击已有节点连接；点空白沿用上一标点类型，不弹标签框。"""
        if not self._scheme:
            self._hint(tr("请先在右侧「标点方案」面板中新建方案"), 4000)
            return
        target = self.itemAt(viewport_pos)
        selected = [it for it in self._scene.selectedItems() if isinstance(it, MarkerItem)]
        if isinstance(target, MarkerItem):
            source = next((it for it in selected if it is not target), None)
            if source is not None:
                self._add_path(source.marker.id, target.marker.id)
            self._scene.clearSelection()
            target.setSelected(True)
            return
        pos = self.mapToScene(viewport_pos)
        kind = self._last_marker_type or "walk"
        marker = Marker.new(kind, max(0.0, min(1.0, pos.x() / self._img_w)),
                            max(0.0, min(1.0, pos.y() / self._img_h)))
        self._scheme.markers.append(marker)
        self._last_marker_type = kind
        self._rebuild_markers()
        self._scene.clearSelection()
        self._marker_items[marker.id].setSelected(True)
        self.win.persist_schemes()

    def _edit_clicked_marker(self, item):
        self._scene.clearSelection()
        item.setSelected(True)
        self._edit_marker()

    def _edit_marker(self):
        its = [it for it in self._scene.selectedItems() if isinstance(it, MarkerItem)]
        if not its:
            return
        it = its[0]; m = it.marker
        dlg = QDialog(self); dlg.setWindowTitle(tr("编辑标点"))
        from PySide6.QtWidgets import QFormLayout, QLineEdit, QDialogButtonBox, QTextEdit, QVBoxLayout
        form = QFormLayout()
        cb = QComboBox()
        for key, name in MARKER_TYPE_CHOICES:
            cb.addItem(tr(name), key)
        cb.setPlaceholderText(tr("保留原类型"))
        cb.setCurrentIndex(cb.findData(m.type)); form.addRow(tr("类型"), cb)
        le = QLineEdit(m.label); form.addRow(tr("标签"), le)
        te = QTextEdit(m.note or ""); form.addRow(tr("备注"), te)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dlg.accept); btns.rejected.connect(dlg.reject)
        v = QVBoxLayout(); v.addLayout(form); v.addWidget(btns); dlg.setLayout(v)
        if dlg.exec():
            if cb.currentIndex() >= 0:
                m.type = cb.currentData()
            m.label = le.text(); m.note = te.toPlainText()
            it.setPixmap(self.make_marker_pixmap(m.type))
            self._update_sniper_sites()
            self._redraw_paths()
            self.win.persist_schemes()

    def _delete_markeritem(self, it: MarkerItem):
        m = it.marker
        if self._connect_from == m.id:
            self.cancel_connect()
        self._scheme.paths = [p for p in self._scheme.paths if p.from_id != m.id and p.to_id != m.id]
        self._scheme.markers = [x for x in self._scheme.markers if x.id != m.id]
        area = self._sniper_sites.get(m.id)
        if area:
            self._scheme.areas.remove(area)
        self._rebuild_markers()
        if area:
            self._rebuild_areas()
        self.win.persist_schemes()

    def _start_connect(self, src: MarkerItem):
        """列表选目标(点叠在一起点不准时的兜底)。

        列表只显示标点标签或类型名。
        默认入口是 `start_connect()` 的地图点选。
        """
        names: dict[str, str] = {}
        for it in self._marker_items.values():
            if it is src:
                continue
            m = it.marker
            names[m.id] = m.label or tr(MARKER_TYPES.get(m.type, ("自定义", "", ""))[0])
        if not names:
            QMessageBox.information(self, tr("提示"), tr("暂无其他标点可连接。"))
            return
        labels = list(names.values())
        sel, ok = QInputDialog.getItem(self, tr("连线到"), tr("选择目标标点:"), labels, 0, False)
        if not ok or sel not in labels:
            return
        self._add_path(src.marker.id, list(names.keys())[labels.index(sel)])

    def start_connect(self, src: MarkerItem) -> None:
        """开始连线，接下来在地图上点选目标标点。"""
        self.cancel_area_edit()
        self._connect_from = src.marker.id
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)      # 让 Esc 能取消
        self.setFocus()
        self.setDragMode(QGraphicsView.DragMode.NoDrag)      # 独占左键, 免得变成拖地图
        self._hint(tr("选择连线目标 · Esc 取消"))
        self.interaction_changed.emit()

    def cancel_connect(self) -> None:
        self._connect_from = None
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self._hint(tr("已取消连线"), 3000)
        self.interaction_changed.emit()

    def _add_path(self, from_id: str, to_id: str) -> None:
        """加一条连线(重复不加), 立即重画并落盘。"""
        if not self._scheme or not from_id or from_id == to_id:
            return
        ids = {marker.id for marker in self._scheme.markers}
        if from_id not in ids or to_id not in ids:
            return
        if not any(p.from_id == from_id and p.to_id == to_id for p in self._scheme.paths):
            self._scheme.paths.append(PathLink(from_id=from_id, to_id=to_id, enabled=True))
        self._redraw_paths()
        self.win.persist_schemes()

    def _delete_path(self, link, reverse=None) -> None:
        """删除一条方案连线。"""
        if not self._scheme:
            return
        previous = self._scheme.paths
        self._scheme.paths = [p for p in previous if p is not link and p is not reverse]
        if not self.win.persist_schemes():
            self._scheme.paths = previous
        self._redraw_paths()

    def _rename_scheme(self):
        if not self._scheme:
            return
        name, ok = QInputDialog.getText(self, tr("重命名方案"), tr("方案名:"), text=self._scheme.name)
        if ok and name:
            self._scheme.name = name
            self.active_scheme_changed.emit()
            self.win.persist_schemes()

    def _new_scheme(self):
        name, ok = QInputDialog.getText(self, tr("新建方案"), tr("方案名:"))
        if not ok:
            return
        self.win.new_scheme(name or tr("未命名方案"))
