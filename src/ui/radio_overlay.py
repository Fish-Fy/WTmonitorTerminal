"""Map callouts and north-up aircraft bearing markers."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen

from ..agent.live_maps import map_geometry


def bearing_position(area, bearing):
    """Place a clockwise bearing on the inset map boundary, north at the top."""
    angle = math.radians(bearing)
    dx, dy = math.sin(angle), -math.cos(angle)
    half_width, half_height = area.width() / 2, area.height() / 2
    scale = 1 / max(abs(dx) / max(1, half_width), abs(dy) / max(1, half_height))
    return area.center() + QPointF(dx * scale, dy * scale)


def paint_radio_alerts(view, painter):
    window = view.win
    store = getattr(window, "_radio_alerts", None)
    planning = getattr(window, "_map_locked", False) and view is getattr(window, "map_view", None)
    if store is None or planning or view._base is None:
        return
    geometry = map_geometry(view._radio_info)
    if geometry is None:
        return
    now = window._clock()
    alerts = store.active(now)
    painter.save()
    x, y, width, height = geometry
    for alert in alerts:
        color = QColor("#f5df35" if int((now - alert.started) * 2) % 2 == 0 else "#378cff")
        if alert.bounds is None:
            continue
        left, top, right, bottom = alert.bounds
        cell = QRectF((left - x) / width * view._img_w, (y - top) / height * view._img_h,
                      (right - left) / width * view._img_w, (top - bottom) / height * view._img_h)
        pen = QPen(color, 2)
        pen.setCosmetic(True)
        painter.setPen(pen)
        fill = QColor(color)
        fill.setAlpha(65)
        painter.setBrush(fill)
        painter.drawRect(cell)
        # Keep the exclamation ring readable at every map zoom.
        point = view.viewportTransform().map(cell.center())
        painter.save()
        painter.resetTransform()
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(point, 10, 10)
        painter.drawText(QRectF(point.x() - 8, point.y() - 9, 16, 18), Qt.AlignCenter, "!")
        painter.restore()

    visible = view.viewportTransform().mapRect(QRectF(0, 0, view._img_w, view._img_h))
    area = visible.intersected(QRectF(view.viewport().rect())).adjusted(26, 26, -26, -26)
    if area.width() > 0 and area.height() > 0:
        painter.resetTransform()
        for alert in alerts:
            if alert.bearing is None:
                continue
            point = bearing_position(area, alert.bearing)
            painter.save()
            painter.translate(point)
            plane = QPainterPath()
            plane.moveTo(0, -11)
            for px, py in ((2, -4), (11, 1), (11, 4), (2, 1), (2, 7),
                           (5, 9), (5, 11), (0, 9), (-5, 11), (-5, 9),
                           (-2, 7), (-2, 1), (-11, 4), (-11, 1), (-2, -4)):
                plane.lineTo(px, py)
            plane.closeSubpath()
            painter.setPen(QPen(QColor("#131b26"), 2))
            painter.setBrush(QColor("#ffce32"))
            painter.drawPath(plane)
            painter.restore()
            painter.setPen(QColor("#ffdc55"))
            label = QRectF(point.x() - 28, point.y() + 12, 56, 16)
            painter.drawText(label, Qt.AlignCenter, f"{alert.bearing:03.0f}°")
    painter.restore()
