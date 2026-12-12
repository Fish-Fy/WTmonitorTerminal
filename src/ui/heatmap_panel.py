"""Display controls shared by the live map and the library."""
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QLabel,
    QSlider,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from ..agent.uiprefs import HEATMAP_CONTROLS
from ..i18n import tr


class _HeatmapSlider(QSlider):
    def initStyleOption(self, option):
        super().initStyleOption(option)
        thickness = self.style().pixelMetric(
            QStyle.PixelMetric.PM_SliderThickness, option, self
        )
        vertical_padding = max(0, (option.rect.height() - thickness) // 2)
        option.rect = option.rect.adjusted(3, vertical_padding, -3, -vertical_padding)


class HeatmapPanel(QWidget):
    def __init__(self, window, *, library=False, preview=None):
        super().__init__()
        self._window = window
        self._switch_key = "heatmap_library" if library else "heatmap_live"
        self._preview = preview
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enabled_check = QCheckBox(tr("显示热力图"))
        self.enabled_check.toggled.connect(self._toggle)
        layout.addWidget(self.enabled_check)
        self._controls = QGridLayout()
        self._controls.setColumnStretch(1, 1)
        layout.addLayout(self._controls)
        self.sliders = {}
        self._values = {}
        for row, (key, (label, maximum)) in enumerate(HEATMAP_CONTROLS.items()):
            name = tr(label)
            caption = QLabel(name)
            slider = _HeatmapSlider(Qt.Orientation.Horizontal)
            slider.setMinimumHeight(max(22, slider.sizeHint().height() + 6))
            slider.setRange(0, maximum)
            slider.setSingleStep(5)
            slider.setPageStep(10)
            slider.setTracking(False)
            slider.setAccessibleName(name)
            if key in {"heatmap_opacity", "map_base_opacity"}:
                slider.setToolTip(tr("0% 完全透明，100% 为原图透明度。"))
            caption.setBuddy(slider)
            value_label = QLabel()
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._controls.addWidget(caption, row, 0)
            self._controls.addWidget(slider, row, 1)
            self._controls.addWidget(value_label, row, 2)
            self.sliders[key] = slider
            self._values[key] = value_label
            slider.sliderMoved.connect(lambda value, label=value_label: label.setText(f"{value}%"))
            slider.valueChanged.connect(lambda value, option=key: window.set_heatmap_option(option, value))
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setProperty("muted", True)
        layout.addWidget(self.status)
        self.refresh()

    def _toggle(self, enabled):
        if enabled and self._preview is not None:
            self._preview()
        self._window.set_heatmap_option(self._switch_key, enabled)

    def refresh(self):
        prefs = self._window.ui_prefs
        enabled = getattr(prefs, self._switch_key)
        with QSignalBlocker(self.enabled_check):
            self.enabled_check.setChecked(enabled)
        for key, slider in self.sliders.items():
            value = getattr(prefs, key)
            with QSignalBlocker(slider):
                slider.setValue(value)
            self._values[key].setText(f"{value}%")
        status = self._window.heatmap_status if enabled else ""
        self.status.setText(status)
        self.status.setVisible(bool(status))
