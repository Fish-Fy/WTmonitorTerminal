"""空图是唯一坐标系，陆图只增加底图细节，不复制单位或收取鼠标事件。"""
from math import atan2, degrees, exp, log
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QGraphicsRectItem, QGraphicsView

from ..agent.adaptive_map import Approach, Camera, GroundFrame, friendly_airport
from ..i18n import tr
from .overlay import hud_item_rects


class GroundLayer(QGraphicsRectItem):
    def __init__(self, image, rect):
        super().__init__(rect)
        self.image = image
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setZValue(.1)
        self.setPen(QPen(Qt.NoPen))
        self.hide()

    def paint(self, painter, option, widget=None):
        box = self.rect()
        painter.drawImage(box, self.image)
        for color, width in (("#ab0b282c", 4), ("#c689f7dc", 1.5)):
            pen = QPen(QColor(color), width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(box)
        pen = QPen(QColor("#94ffe4"), 3)
        pen.setCosmetic(True)
        painter.setPen(pen)
        size = min(box.width() / 9, 16 / painter.worldTransform().m11())
        for corner, sx, sy in ((box.topLeft(), 1, 1), (box.topRight(), -1, 1),
                               (box.bottomLeft(), 1, -1), (box.bottomRight(), -1, -1)):
            painter.drawPolyline(QPolygonF([corner + QPointF(sx * size, 0), corner,
                                            corner + QPointF(0, sy * size)]))


class AdaptiveView:
    def __init__(self, view):
        self.view = view
        self.layer = self.approach = self.airport = None
        self.paused = False
        self.camera = self.goal = Camera()
        self.timer = QTimer(view, interval=32)
        self.timer.timeout.connect(self.advance)

    @property
    def active(self):
        return self.layer is not None

    def configure(self, air, ground):
        view = self.view
        frame = GroundFrame.between(air.info, ground.info) if air and ground else None
        if not frame or ground.image.isNull():
            self.clear(restore=True)
            return
        box = QRectF(frame.left * view._img_w, frame.top * view._img_h,
                     frame.width * view._img_w, frame.height * view._img_h)
        if self.active and self.approach.frame == frame and self.layer.rect() == box:
            if self.layer.image is not ground.image:
                self.layer.image = ground.image
                self.layer.update()
            return
        self.clear()
        self.approach = Approach(frame)
        self.layer = GroundLayer(ground.image, box)
        view.scene().addItem(self.layer)
        view._clear_fixed_crop_layout()
        self.apply(Camera())
        view.display_settings_changed.emit()

    def clear(self, *, restore=False):
        if not self.active:
            return
        view = self.view
        self.timer.stop()
        view.scene().removeItem(self.layer)
        self.layer = self.approach = self.airport = None
        self.camera = self.goal = Camera()
        self.paused = False
        view._fit_locked = view.follow_active
        if restore and not (view.fixed_crop and view._layout_fixed_crop()):
            if view.follow_active:
                view._layout_follow_grid()
                view.refresh_display()
            else:
                view.fit_whole_map()
        view.display_settings_changed.emit()
        view.viewport().update()

    def freeze(self):
        self.timer.stop()
        self.airport = None
        self.view.viewport().update()

    def pause(self):
        self.paused = True
        self.timer.stop()

    def resume(self):
        if self.active:
            self.timer.stop()
            self.paused = self.view._fit_locked = False
            self.apply(self.goal)
            self.view._refresh_fitted_view()
            self.view.display_settings_changed.emit()

    def observe(self, player, objects):
        v = self.view
        if (not player or player.type != "aircraft" or player.x is None or player.y is None
                or not (0 <= player.x <= 1 and 0 <= player.y <= 1)):
            self.freeze()
            return
        self.airport = friendly_airport(objects, player, self.approach.frame)
        self.goal = self.approach.observe(player.x, player.y, v.win._clock(), v.overlay._st)
        v.viewport().update()
        if not self.paused and self.camera != self.goal and not self.timer.isActive():
            self.last = monotonic()
            self.timer.start()

    def advance(self):
        if self.paused or not self.active or self.view.has_active_plan_edit():
            self.timer.stop()
            return
        now = monotonic()
        dt, self.last = min(.1, now - self.last), now
        old, goal = self.camera, self.goal
        # 平滑约 8 Hz 的遥测帧，并限制切换载具、重生或丢帧后的单次变焦。
        delta = log(goal.zoom / old.zoom)
        factor = min(1 - exp(-dt / .115), dt * 2.3 / max(abs(delta), 1e-9))
        if (abs(delta) < .0003 and abs(goal.opacity - old.opacity) < .002
                and max(abs(goal.x - old.x), abs(goal.y - old.y)) * goal.zoom < .00025):
            self.timer.stop()
            self.apply(goal)
            self.view._refresh_fitted_view()
            return

        def mix(a, b):
            return a + (b - a) * factor

        self.apply(Camera(mix(old.x, goal.x), mix(old.y, goal.y),
                          old.zoom * exp(delta * factor), mix(old.opacity, goal.opacity)))

    def apply(self, camera):
        self.camera = camera
        v = self.view
        self.layer.setOpacity(camera.opacity * v._base_opacity)
        self.layer.setVisible(camera.opacity > .001)
        scale = camera.zoom * min(v.viewport().width() / v._img_w, v.viewport().height() / v._img_h)
        if scale <= 0:
            return
        v._zoom = scale
        v._strip_h = max(0, round(v.viewport().height() - v._img_h * scale))
        anchor = v.transformationAnchor()
        v.setTransformationAnchor(QGraphicsView.NoAnchor)
        v.setTransform(QTransform.fromScale(scale, scale))
        v.centerOn(camera.x * v._img_w, camera.y * v._img_h)
        v.setTransformationAnchor(anchor)
        v._rebuild_marker_sizes()
        v._guard_radius = v._ratio_to_radius(v._guard_ratio)
        v.guard_radius_changed.emit(v._guard_radius)
        if v._guard_item is not None and v._last_player_xy:
            x, y = v._last_player_xy
            rx, ry = v._guard_radius * v._img_w, v._guard_radius * v._img_h
            v._guard_item.setRect(x - rx, y - ry, 2 * rx, 2 * ry)
        v._pin_overlay()
        v.viewport().update()

    def paint(self, painter):
        v = self.view
        me = v._player_obj
        if (not self.active or not me or v._objs_stale or v._public_layout
                or self.paused or v.has_active_plan_edit()):
            return
        vp = v.viewport().rect()
        if min(vp.width(), vp.height()) < 160:
            return
        ov = v.overlay
        panels = list(hud_item_rects(vp.width(), vp.height(), v._strip_h,
                                     ov.items, ov.size_px).values()) if ov.flight_active else []
        painter.save()
        painter.resetTransform()
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        if vp.width() > 290:
            pixels = v._img_w * v._zoom / self.approach.frame.metres_x
            metres = next((n for n in (20000, 10000, 5000, 2000, 1000, 500, 250, 100, 50)
                           if n * pixels <= 105), 10)
            length = metres * pixels
            text = f"{metres/1000:g} km" if metres >= 1000 else f"{metres} m"
            text += f"   ×{self.camera.zoom:.1f}"
            box = QRectF(10, vp.height() - 36, length + QFontMetrics(font).horizontalAdvance(text) + 31, 26)
            if not any(box.intersects(QRectF(r)) for r in panels):
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(9, 25, 34, 211))
                painter.drawRoundedRect(box, 5, 5)
                painter.setPen(QPen(QColor("#b5efdf"), 2))
                y = box.center().y()
                painter.drawPolyline(QPolygonF([QPointF(20, y-3), QPointF(20, y+3),
                                                QPointF(20+length, y+3), QPointF(20+length, y-3)]))
                painter.drawText(box.adjusted(length+21, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
                panels.append(box.toRect())
        if self.airport:
            self._paint_airport(painter, me, vp, panels)
        painter.restore()

    def _paint_airport(self, painter, me, vp, panels):
        v = self.view
        x, y, metres = self.airport
        target = v.mapFromScene(x * v._img_w, y * v._img_h)
        pos = v.mapFromScene(me.x * v._img_w, me.y * v._img_h)
        if vp.contains(target) or not vp.contains(pos):
            return
        # 沿飞机到跑道的射线与视口相交，标签贴边并避开飞机。
        dx, dy = target.x() - pos.x(), target.y() - pos.y()
        ratios = [(limit - start) / step for start, step, limit in (
            (pos.x(), dx, vp.right() if dx > 0 else 0), (pos.y(), dy, vp.bottom() if dy > 0 else 0))
                  if step]
        k = min(ratios)
        ax = min(vp.right() - 13, max(13, pos.x() + k * dx))
        ay = min(vp.bottom() - 13, max(13, pos.y() + k * dy))
        text = tr("机场 {0:.1f} km", metres / 1000)
        width = QFontMetrics(painter.font()).horizontalAdvance(text) + 18
        panels.append(QRectF(pos.x()-22, pos.y()-22, 44, 44).toRect())
        vertical_edge = ax <= 13 or ax >= vp.right()-13
        choices = []
        for offset in (0, -48, 48, -96, 96, -160, 160, -220, 220, -300, 300):
            x = min(vp.right()-13, max(13, ax if vertical_edge else ax+offset))
            y = min(vp.bottom()-13, max(13, ay+offset if vertical_edge else ay))
            box = QRectF(min(vp.width()-width-27, max(27, x-width/2)),
                         min(vp.height()-55, max(27, y-14)), width, 28)
            area = box.united(QRectF(x-11, y-11, 22, 22))
            overlap = sum(area.intersects(QRectF(r)) for r in panels)
            choices.append((overlap, x, y, box))
            if not overlap:
                break
        _, ax, ay, box = min(choices, key=lambda choice: choice[0])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(9, 25, 34, 230))
        painter.drawRoundedRect(box, 6, 6)
        painter.setPen(QColor("#90deff"))
        painter.drawText(box, Qt.AlignCenter, text)
        painter.translate(ax, ay)
        painter.rotate(degrees(atan2(dy, dx)))
        for color, thickness in (("#071820", 7), ("#79d9ff", 3)):
            painter.setPen(QPen(QColor(color), thickness))
            painter.drawPolyline(QPolygonF([QPointF(-5, -8), QPointF(5, 0), QPointF(-5, 8)]))
