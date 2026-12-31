"""侧栏手机连接入口。"""
import ipaddress
import logging
from urllib.parse import urlsplit
import sys
import threading

try:
    import segno
except Exception:                    # pragma: no cover - 缺失时仍可复制地址
    segno = None

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..i18n import tr
from ..web.firewall import repair_hotspot_rule, repair_lan_rule
from .sidebar_settings import map_mode_combo

log = logging.getLogger(__name__)
HOTSPOT_IPV4 = "192.168.137.1"
QR_BORDER = 4                        # 二维码四模块白色静区
QR_TARGET_PX = 210                   # 窄侧栏内的目标显示宽度（按整数模块缩放）


def qr_matrix(url: str, border: int = QR_BORDER) -> list[list[int]]:
    """离线生成标准二维码矩阵（含白色静区），1 为黑、0 为白。"""
    if segno is None:
        raise RuntimeError("segno 未安装")
    qr = segno.make_qr(url, error="m")
    rows = [[1 if cell else 0 for cell in row] for row in qr.matrix]
    if not rows or any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("二维码矩阵无效")
    if border:
        width = len(rows[0]) + border * 2
        blank = [0] * width
        rows = ([blank[:] for _ in range(border)]
                + [[0] * border + row + [0] * border for row in rows]
                + [blank[:] for _ in range(border)])
    return rows


def qr_image(url: str, max_px: int = QR_TARGET_PX, border: int = QR_BORDER) -> QImage:
    """生成黑白、整数模块像素的二维码图像（不缩放，保持清晰）。"""
    rows = qr_matrix(url, border=border)
    size = len(rows)
    scale = max(1, max(int(max_px), 1) // size)
    pixels = size * scale
    image = QImage(pixels, pixels, QImage.Format.Format_RGB32)
    image.fill(0xFFFFFFFF)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.GlobalColor.black)
        for y, row in enumerate(rows):
            start = None
            for x in range(len(row) + 1):
                dark = x < len(row) and bool(row[x])
                if dark and start is None:
                    start = x
                elif not dark and start is not None:
                    painter.drawRect(start * scale, y * scale, (x - start) * scale, scale)
                    start = None
    finally:
        painter.end()
    return image


def is_hotspot_url(url: str) -> bool:
    try:
        return (urlsplit(url).hostname or "") == HOTSPOT_IPV4
    except ValueError:
        return False


def is_lan_url(url: str) -> bool:
    try:
        address = ipaddress.IPv4Address(urlsplit(url).hostname or "")
    except ValueError:
        return False
    return (address.is_private and not address.is_loopback and not address.is_link_local
            and not address.is_unspecified and str(address) != HOTSPOT_IPV4)


class PhonePanel(QWidget):
    _repair_result = Signal(int)             # 后台线程 → 界面线程（排队连接）

    def __init__(self, window):
        super().__init__()
        self.mirror = window.phone_mirror
        self._repair_process = None          # 防火墙操作进行中时为后台线程
        self._repair_result.connect(self._repair_finished)
        self._repair_port = None
        self._repair_kind = "hotspot"
        self._copied_url = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        title = QLabel(tr("手机浏览器显示"))
        title.setProperty("pageTitle", True)
        layout.addWidget(title)
        hint = QLabel(tr("手机连同一路由器的 Wi-Fi，扫码打开网页。电脑可接网线，无需开热点。"))
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        layout.addWidget(hint)
        enable_row = QHBoxLayout()
        enable_row.setSpacing(6)
        self.enable = QCheckBox(tr("开启手机显示"))
        self.enable.toggled.connect(self._toggle)
        enable_row.addWidget(self.enable)
        enable_row.addStretch(1)
        enable_row.addWidget(QLabel(tr("端口")))
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(window.cfg.web.port or 8321)
        enable_row.addWidget(self.port)
        layout.addLayout(enable_row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.addresses = QComboBox()
        self.addresses.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.addresses.setMinimumContentsLength(14)
        self.addresses.setMaxVisibleItems(10)
        self.addresses.setPlaceholderText(tr("开启后显示手机访问地址"))
        self.addresses.setAccessibleName(tr("手机访问地址"))
        self.addresses.setToolTip(tr("无法连接时，请检查专用网络防火墙和路由器设备隔离。"))
        self.addresses.currentIndexChanged.connect(self._address_changed)
        layout.addWidget(self.addresses)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr.setWordWrap(True)
        self.qr.setFixedWidth(QR_TARGET_PX)
        self.qr.setAccessibleName(tr("手机访问二维码"))
        layout.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignHCenter)
        button_row = QHBoxLayout()
        button_row.setSpacing(6)
        self.copy = QPushButton(tr("复制"))
        self.copy.setToolTip(tr("复制手机地址"))
        self.copy.clicked.connect(self._copy)
        self.preview = QPushButton(tr("预览"))
        self.preview.setToolTip(tr("本机预览"))
        self.preview.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.mirror.local_url)))
        refresh = QPushButton(tr("刷新"))
        refresh.setToolTip(tr("刷新网络地址"))
        refresh.clicked.connect(self.refresh)
        button_row.addWidget(self.copy)
        button_row.addWidget(self.preview)
        button_row.addWidget(refresh)
        layout.addLayout(button_row)
        map_row = QHBoxLayout()
        map_row.setSpacing(6)
        map_label = QLabel(tr("战局地图"))
        self.map_mode = map_mode_combo(window, "phone")
        map_label.setBuddy(self.map_mode)
        self.map_mode.setAccessibleName(map_label.text())
        map_row.addWidget(map_label)
        map_row.addStretch(1)
        map_row.addWidget(self.map_mode)
        layout.addLayout(map_row)
        self.network_hint = QLabel(tr("打不开？检查防火墙和路由器设备隔离。"))
        self.network_hint.setWordWrap(True)
        self.network_hint.setProperty("muted", True)
        self.network_hint.setToolTip(tr("无法连接时，请检查专用网络防火墙和路由器设备隔离。"))
        layout.addWidget(self.network_hint)
        self.lan_section = QWidget()
        lan_layout = QVBoxLayout(self.lan_section)
        lan_layout.setContentsMargins(0, 0, 0, 0)
        lan_layout.setSpacing(6)
        self.lan_repair = QPushButton(tr("允许局域网访问（管理员）"))
        self.lan_repair.clicked.connect(self._repair_lan)
        self.lan_repair.setToolTip(tr(
            "仅允许专用网络本地子网访问当前程序的 TCP 端口；点击后需手动确认 Windows 管理员提示，规则会保留。"))
        self.allow_lan = self.lan_repair       # 兼容按操作名查找的调用方
        lan_layout.addWidget(self.lan_repair)
        self.lan_status = QLabel(tr("仅限专用网络的本地子网。确认后保留当前程序和端口的规则。"))
        self.lan_status.setWordWrap(True)
        self.lan_status.setProperty("muted", True)
        self.lan_status.setToolTip(tr(
            "仅允许专用网络本地子网访问当前程序 TCP 端口；需手动确认 Windows 管理员提示，规则会保留，不自动修改防火墙。"))
        lan_layout.addWidget(self.lan_status)
        layout.addWidget(self.lan_section)
        self.hotspot_section = QWidget()
        hotspot_layout = QVBoxLayout(self.hotspot_section)
        hotspot_layout.setContentsMargins(0, 0, 0, 0)
        hotspot_layout.setSpacing(6)
        self.repair = QPushButton(tr("修复热点连接（管理员）"))
        self.repair.clicked.connect(self._repair_hotspot)
        self.repair.setToolTip(tr("允许 192.168.137.0/24 热点网段访问当前手机显示 TCP 端口；规则会保留，重复点击可修复。"))
        hotspot_layout.addWidget(self.repair)
        self.repair_status = QLabel(tr("手机连接电脑热点时，使用 192.168.137.1 的地址。打不开可点击修复，并允许 Windows 管理员确认。"))
        self.repair_status.setWordWrap(True)
        self.repair_status.setProperty("muted", True)
        hotspot_layout.addWidget(self.repair_status)
        layout.addWidget(self.hotspot_section)
        layout.addStretch(1)
        self.mirror.changed.connect(self.refresh)
        self._poll = QTimer(self)
        self._poll.setInterval(3000)
        self._poll.timeout.connect(self._check_connections)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._check_connections()
        self._poll.start()

    def hideEvent(self, event):
        self._poll.stop()
        super().hideEvent(event)

    def _check_connections(self):
        if not self.mirror.running or self.addresses.view().isVisible() or self._repair_process:
            return
        urls = self.mirror.urls()
        if urls != [self.addresses.itemText(i) for i in range(self.addresses.count())]:
            self.refresh()
        else:
            self._update_status()

    def selected_url(self) -> str:
        return self.addresses.currentText().strip()

    def _address_changed(self, _index=0):
        self._copied_url = None
        self._update_address_view()
        self._update_status()

    def _toggle(self, on):
        if on:
            self.mirror.start(self.port.value())
        else:
            self.mirror.stop()
        self.refresh()

    def _copy(self):
        url = self.selected_url()
        if url:
            QApplication.clipboard().setText(url)
            self._copied_url = url
            self._update_status()
            QTimer.singleShot(1800, self, self._clear_copy_notice)

    def _clear_copy_notice(self):
        self._copied_url = None
        self._update_status()

    def _repair_hotspot(self):
        if (self._repair_process is not None or not self.mirror.running
                or sys.platform != "win32" or not is_hotspot_url(self.selected_url())):
            return
        self._start_repair("hotspot", repair_hotspot_rule)

    def _repair_lan(self):
        if (self._repair_process is not None or not self.mirror.running
                or sys.platform != "win32" or not is_lan_url(self.selected_url())):
            return
        self._start_repair("lan", repair_lan_rule)

    _allow_lan = _repair_lan

    def _start_repair(self, kind, repair):
        self._repair_kind = kind
        self._repair_port = port = self.mirror.server.bound_port

        def work():
            try:
                code = repair(port)
            except Exception:                 # noqa: BLE001 - 结果必须回到界面，否则按钮一直不可用
                logging.getLogger(__name__).exception("%s防火墙修复异常", "局域网" if kind == "lan" else "热点")
                code = -1
            self._repair_result.emit(code)

        self._repair_process = threading.Thread(target=work, name=f"firewall-{kind}", daemon=True)
        status = self.lan_status if kind == "lan" else self.repair_status
        status.setText(tr("等待 Windows 管理员确认并配置防火墙…"))
        self.refresh()
        self._repair_process.start()

    def _repair_finished(self, code):
        if code == -1:
            message = tr("防火墙修复异常结束，请重试。")
        elif code == 0 and self._repair_kind == "lan":
            message = tr('局域网防火墙已允许访问（端口 {0}）。请在手机刷新当前地址。', self._repair_port)
        elif code == 0:
            message = tr('热点防火墙已修复（端口 {0}）。请在手机刷新 192.168.137.1 的地址。', self._repair_port)
        elif code == 1223:
            message = tr("已取消管理员确认，防火墙未修改。可再次点击修复。")
        else:
            message = tr("防火墙修复失败，请重试；若电脑受单位策略管理，请联系管理员。")
        self._repair_done(message)

    def _repair_done(self, message):
        if self._repair_process is None:
            return
        kind = self._repair_kind
        self._repair_process = None
        status = self.lan_status if kind == "lan" else self.repair_status
        status.setText(message)
        self.refresh()

    def _update_address_view(self):
        url = self.selected_url()
        if url:
            try:
                pixmap = QPixmap.fromImage(qr_image(url))
                if pixmap.isNull():
                    raise RuntimeError("二维码图像为空")
                self.qr.setText("")
                self.qr.setPixmap(pixmap)
            except Exception as exc:      # noqa: BLE001 - 二维码失败不影响复制
                log.warning("生成手机访问二维码失败：%s", exc)
                self.qr.clear()
                self.qr.setText(tr("二维码生成失败，仍可复制下方地址。"))
            self.qr.setToolTip(url)
        else:
            self.qr.clear()
            self.qr.setToolTip("")
        self.copy.setEnabled(bool(url))
        hotspot = bool(url) and is_hotspot_url(url)
        lan = bool(url) and is_lan_url(url)
        self.network_hint.setVisible(bool(url) and not hotspot)
        self.lan_section.setVisible(lan and self.mirror.running and sys.platform == "win32")
        self.hotspot_section.setVisible(hotspot)
        self.repair.setEnabled(hotspot and self.mirror.running and sys.platform == "win32"
                               and self._repair_process is None)
        self.lan_repair.setEnabled(lan and self.mirror.running and sys.platform == "win32"
                                   and self._repair_process is None)

    def _reset_repair_notices(self):
        self.lan_status.setText(tr("仅限专用网络的本地子网。确认后保留当前程序和端口的规则。"))
        self.repair_status.setText(tr("手机连接电脑热点时，使用 192.168.137.1 的地址。打不开可点击修复，并允许 Windows 管理员确认。"))

    def _update_status(self):
        running = self.mirror.running
        url = self.selected_url()
        error = self.mirror.error
        if error:
            text = error
        elif self._copied_url and self._copied_url == url:
            text = tr("地址已复制")
        elif not running:
            text = tr("当前未开启")
        elif self.addresses.count():
            bus = getattr(self.mirror, "bus", None)
            count = bus.viewer_count() if bus else 0
            text = tr("已连接 {0} 个页面（含预览）", count) if count else tr("已开启，等待扫码连接")
        else:
            text = tr("已开启，但未检测到局域网地址；请检查电脑网络或 config.yaml 的 web.host")
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def refresh(self):
        running = self.mirror.running
        blocker = QSignalBlocker(self.enable)
        self.enable.setChecked(running)
        del blocker
        urls = self.mirror.urls()
        previous = self.selected_url()
        blocker = QSignalBlocker(self.addresses)
        self.addresses.clear()
        for url in urls:
            self.addresses.addItem(url)
        index = self.addresses.findText(previous) if previous else -1
        if index < 0 and urls:
            index = 0
        self.addresses.setCurrentIndex(index)
        del blocker
        if self.selected_url() != previous or not running:
            self._copied_url = None
        if not running and self._repair_process is None:
            self._reset_repair_notices()
        self.port.setEnabled(not running)
        self.enable.setEnabled(self._repair_process is None)
        self.preview.setEnabled(running)
        self._update_address_view()
        self._update_status()
