"""A non-interactive map layer that decodes and recolors one map at a time."""
from io import BytesIO
import logging
from zipfile import BadZipFile
from zlib import error as ZlibError

from PIL import Image, ImageChops
from PySide6.QtCore import QObject, QRectF, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QGraphicsItem


log = logging.getLogger(__name__)


def _contrast_table(amount):
    # Keep the transparent and opaque endpoints fixed while changing the midtones.
    strength = (amount - 100) / 100
    result = []
    for value in range(256):
        alpha = value / 255
        delta = 2 * alpha * (1 - alpha) * (2 * alpha - 1)
        result.append(max(0, min(255, round(255 * (alpha + strength * delta)))))
    return result


def _adjust(image, contrast, red, blue):
    if (contrast, red, blue) == (100, 100, 100):
        return image
    r, g, b, alpha = image.split()
    alpha = alpha.point(_contrast_table(contrast))
    strength_mask = [0] + [255] * 255
    for strength, color, opposite in ((red, r, b), (blue, b, r)):
        if strength != 100:
            mask = ImageChops.subtract(color, opposite).point(strength_mask)
            boosted = alpha.point([min(255, round(value * strength / 100)) for value in range(256)])
            alpha = Image.composite(boosted, alpha, mask)
    return Image.merge("RGBA", (r, g, b, alpha))


def _decode(asset, contrast, red, blue):
    with Image.open(BytesIO(asset.read()), formats=["WEBP"]) as source:
        if source.size != asset.size:
            raise ValueError("Unexpected heatmap dimensions")
        image = _adjust(source.convert("RGBA"), contrast, red, blue)
        return QImage(image.tobytes(), image.width, image.height,
                      QImage.Format.Format_RGBA8888).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


class _HeatmapItem(QGraphicsItem):
    def __init__(self):
        super().__init__()
        self._target = QRectF()
        self._bounds = QRectF()
        self.image = None
        self.setZValue(.5)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.hide()

    def boundingRect(self):
        return QRectF(self._bounds)

    def place(self, viewport, placement):
        x, y, width, height = placement
        self.prepareGeometryChange()
        self._target = QRectF(x * viewport.width(), y * viewport.height(),
                              width * viewport.width(), height * viewport.height())
        self._bounds = self._target.intersected(viewport)
        self.update()

    def paint(self, painter, option, widget=None):
        if self.image is not None:
            painter.setClipRect(self._bounds, Qt.ClipOperation.IntersectClip)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self._target, self.image)


class HeatmapLayer(QObject):
    failed = Signal(bool)
    _decoded = Signal(object, object)

    def __init__(self, view):
        super().__init__(view)
        self._view = view
        self._item = _HeatmapItem()
        view.scene().addItem(self._item)
        self._pending = self._running = self._loaded = None
        self._decoded.connect(self._finish)

    @property
    def visible(self):
        return self._item.isVisible()

    @property
    def read_failed(self):
        return self._pending is not None and self._loaded == self._pending and self._item.image is None

    def suspend(self):
        """Keep only the last decoded image for quick replay comparisons."""
        self._pending = None
        self._item.hide()

    def show_map(self, asset, placement, opacity, contrast, red, blue):
        if asset is None or placement is None:
            self._pending = self._loaded = None
            self._item.image = None
            self._item.hide()
            self.failed.emit(False)
            return
        self._item.place(self._view.scene().sceneRect(), placement)
        self._item.setOpacity(opacity / 100)
        pending = (asset, contrast, red, blue)
        if pending == self._pending:
            return
        self._pending = pending
        if self._loaded is None or self._loaded[0] != asset:
            self._loaded = None
            self._item.hide()
            self._item.image = None
        self._start()
        self.failed.emit(self.read_failed)

    def _start(self):
        if self._pending is None:
            return
        if self._pending == self._loaded:
            self._item.setVisible(self._item.image is not None)
            return
        if self._running is not None:
            return
        self._running = request = self._pending

        def render():
            try:
                image = _decode(*request)
            except (OSError, ValueError, KeyError, BadZipFile, RuntimeError, SyntaxError, MemoryError, ZlibError):
                log.warning("Could not load heatmap for %s", request[0].level, exc_info=True)
                image = None
            try:
                self._decoded.emit(request, image)
            except RuntimeError:
                pass  # The map window was closed before decoding finished.

        QThreadPool.globalInstance().start(render)

    def _finish(self, request, image):
        self._running = None
        if request == self._pending:
            self._loaded = request
            self._item.image = image
            self._item.setVisible(image is not None)
            self._item.update()
            self.failed.emit(image is None)
        else:
            self._start()
