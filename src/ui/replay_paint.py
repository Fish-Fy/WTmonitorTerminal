"""回放散点与连线绘制（视口像素坐标，调用前已 resetTransform）。"""

from PySide6.QtCore import QLineF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen
from .replay_hit import LineIndex

__all__ = ["ReplayLayer", "draw_selection", "paint_replay"]

_KILL = QColor("#ff403d")
_DEATH = QColor("#3896ff")
_KILL_R = 3.6
_DEATH_HALF = 3.2

_BRUSH_KILL = QBrush(_KILL)
_BRUSH_DEATH = QBrush(_DEATH)

# 区域框：半透明浅金底 + 细虚线
_GOLD_FILL = QBrush(QColor(255, 226, 150, 26))
_GOLD_EDGE = QColor(255, 226, 150, 160)
_PEN_BOX = QPen(_GOLD_EDGE)
_PEN_BOX.setWidthF(1.0)
_PEN_BOX.setStyle(Qt.PenStyle.DashLine)

# 细线：普通浅色，悬停白色，其余淡化。
_LINE = QColor(210, 231, 252, 167)
_LINE_HOT = QColor(255, 255, 255)


def _round_pen(color, width):
    pen = QPen(color)
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


_PEN_LINE = _round_pen(_LINE, 1.0)
_PEN_LINE_HOT = _round_pen(_LINE_HOT, 1.5)


def _draw_points(painter, points):
    painter.setPen(Qt.PenStyle.NoPen)
    last = -1
    for typ, x, y in points:
        if typ == 0:
            if last != 0:
                painter.setBrush(_BRUSH_KILL)
                last = 0
            r = _KILL_R
            painter.drawEllipse(QRectF(x - r, y - r, r + r, r + r))
        elif typ == 1:
            if last != 1:
                painter.setBrush(_BRUSH_DEATH)
                last = 1
            h = _DEATH_HALF
            painter.drawRect(QRectF(x - h, y - h, h + h, h + h))


def _draw_endpoint_pair(painter, kx, ky, vx, vy, kill_brush, death_brush):
    r = _KILL_R
    painter.setBrush(kill_brush)
    painter.drawEllipse(QRectF(kx - r, ky - r, r + r, r + r))
    h = _DEATH_HALF
    painter.setBrush(death_brush)
    painter.drawRect(QRectF(vx - h, vy - h, h + h, h + h))


def draw_selection(painter, box, *, fill=True):
    painter.setPen(_round_pen(QColor(10, 14, 19, 180), 2.6 if fill else 4.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(box)
    if fill:
        painter.setPen(_PEN_BOX)
        painter.setBrush(_GOLD_FILL)
    else:
        # Keep the rectangle legible over the dense red/blue texture without tinting it.
        painter.setPen(_round_pen(QColor("#ffe296"), 1.8))
    painter.drawRect(box)


def _draw_pairs(painter, pairs):
    painter.setPen(_PEN_LINE)
    # Limit the time spent in a single PySide call on dense, zoomed layers.
    for start in range(0, len(pairs), 128):
        painter.drawLines([QLineF(*pair) for pair in pairs[start:start + 128]])
    painter.setPen(Qt.PenStyle.NoPen)
    for pair in pairs:
        _draw_endpoint_pair(painter, *pair, _BRUSH_KILL, _BRUSH_DEATH)


def _highlight(painter, pair):
    painter.setPen(_PEN_LINE_HOT)
    painter.drawLine(QLineF(*pair))
    painter.setPen(Qt.PenStyle.NoPen)
    _draw_endpoint_pair(painter, *pair, _BRUSH_KILL, _BRUSH_DEATH)


class ReplayLayer:
    """One transparent raster per current data/viewport, plus one dynamic segment."""

    def __init__(self, size, dpr, points, pairs):
        self.pairs = pairs
        self.index = LineIndex(pairs, size.width(), size.height()) if pairs else None
        self.hot = -1
        self.image = QImage(size * dpr, QImage.Format_ARGB32_Premultiplied)
        self.image.setDevicePixelRatio(dpr)
        self.image.fill(Qt.transparent)
        with QPainter(self.image) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            if pairs:
                _draw_pairs(painter, pairs)
            else:
                _draw_points(painter, points)

    def hit(self, pos):
        if pos is None or self.index is None:
            return -1
        return self.index.nearest(pos.x(), pos.y())

    def dirty_rect(self, index):
        x, y, u, v = self.pairs[index]
        return QRectF(x, y, u-x, v-y).normalized().adjusted(-6,-6,6,6).toAlignedRect()

    def draw(self, painter):
        if self.hot < 0:
            painter.drawImage(0, 0, self.image)
            return
        painter.save()
        painter.setOpacity(painter.opacity() * .25)
        painter.drawImage(0, 0, self.image)
        painter.restore()
        _highlight(painter, self.pairs[self.hot])


def paint_replay(painter, points, pairs, box, hover=None):
    """绘制普通散点或区域回放；box=None 为普通模式。"""
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if box is None:
            _draw_points(painter, points)
        else:
            draw_selection(painter, box)
            device = painter.device()
            dpr = device.devicePixelRatioF()
            size = QSize(device.width(), device.height()) / dpr
            layer = ReplayLayer(size, dpr, (), pairs)
            layer.hot = layer.hit(hover)
            layer.draw(painter)
    finally:
        painter.restore()
