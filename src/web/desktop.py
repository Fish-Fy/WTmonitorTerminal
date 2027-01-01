"""只读手机地图画面，手机和电脑可以选择不同底图。"""
from __future__ import annotations

import ipaddress
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

from ..i18n import language, map_name, tr
from ..agent.roster import STATUS_LABELS, short_name
from ..agent.live_maps import LIVE_FRAME_SEC
from ..agent.zone_respawn import respawn_seconds_for_source
from ..store.markers import load_schemes
from ..ui.map_view import MapView
from .broadcaster import LiveBus
from .server import MirrorServer

log = logging.getLogger(__name__)
_FRAME_INTERVAL_MS = 200
_MAX_EDGE = 2048
_LITE_EDGE = 1280
HOTSPOT_IPV4 = "192.168.137.1"
_VIRTUAL_NAME_HINTS = (
    "virtual", "vmware", "virtualbox", "vbox", "hyper-v", "vethernet", "wsl",
    "docker", "wintun", "wireguard", "tailscale", "zerotier", "hamachi", "radmin",
    "openvpn", "tap-windows", "npcap", "loopback", "wi-fi direct", "wifi direct",
    "bluetooth", "vpn", "clash", "mihomo",
)


def _is_virtual_interface(interface) -> bool:
    try:
        kind = interface.type()
        if (kind == QNetworkInterface.InterfaceType.Virtual
                or getattr(kind, "name", None) == "Virtual"):
            return True
    except Exception:                 # 测试替身或旧版 Qt 可能没有 type()
        pass
    names = []
    for attribute in ("name", "humanReadableName"):
        getter = getattr(interface, attribute, None)
        if callable(getter):
            try:
                value = getter()
            except Exception:
                continue
            if isinstance(value, str):
                names.append(value)
    label = " ".join(names).casefold()
    return any(hint in label for hint in _VIRTUAL_NAME_HINTS)


def _private_address_order(value: str) -> int:
    """常见家庭/办公私网排在其它 IPv4 前面，保持原来的 192.168 → 10 → 其它顺序。"""
    if value.startswith("192.168."):
        return 0
    if value.startswith("10."):
        return 1
    return 2


def lan_addresses() -> list[str]:
    """返回手机上可尝试连接的局域网 IPv4（不丢弃虚拟网卡地址）。

    排序：常规物理网卡（网线/Wi-Fi）优先，其次电脑热点 192.168.137.1，
    最后是虚拟机/VPN 等虚拟网卡；同一档内优先常见私网段。
    """
    best = {}
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if (not flags & QNetworkInterface.InterfaceFlag.IsUp
                or not flags & QNetworkInterface.InterfaceFlag.IsRunning
                or flags & QNetworkInterface.InterfaceFlag.IsLoopBack):
            continue
        virtual = _is_virtual_interface(interface)
        for entry in interface.addressEntries():
            address = entry.ip()
            if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            ip = ipaddress.ip_address(address.toString())
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                continue
            value = str(ip)
            group = 1 if value == HOTSPOT_IPV4 else (2 if virtual else 0)
            key = (group, _private_address_order(value), value)
            if value not in best or key < best[value]:
                best[value] = key
    return sorted(best, key=best.__getitem__)


def _jpeg(image, lite=False) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "JPEG", 82 if lite else 90):
        raise RuntimeError("JPEG encoding failed")
    return bytes(data)


def _mirror_image(view: MapView, lite=False) -> QImage:
    """以更高像素密度重绘原视口及子控件，保持桌面的几何和仪表位置。"""
    viewport = view.viewport()
    width, height = viewport.width(), viewport.height()
    edge = max(width, height, 1)
    density = viewport.devicePixelRatioF()
    if lite:
        density = min(density, _LITE_EDGE / edge)
    else:
        # 小窗口最多按两倍密度绘制，大窗口保留屏幕密度并限制单帧开销。
        density = min(_MAX_EDGE / edge, max(density, min(2.0, 1536 / edge)))
    image = QImage(max(1, round(width * density)), max(1, round(height * density)),
                   QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(density)
    image.fill(0xff0b1015)
    viewport.render(image)
    return image


def _overview(view: MapView, lite=False) -> QImage:
    """直接绘制整幅场景，保留本帧标点和轨迹，完全不移动或缩放原视口。"""
    width, height = view._img_w, view._img_h
    edge = _LITE_EDGE if lite else _MAX_EDGE
    scale = edge / max(width, height)
    image = QImage(max(1, round(width * scale)), max(1, round(height * scale)),
                   QImage.Format.Format_RGB32)
    # 保持同一逻辑尺寸，避免固定像素大小的载具图标在高清模式下变小。
    image.setDevicePixelRatio(edge / _LITE_EDGE)
    image.fill(0xff0b1015)
    painter = QPainter(image)
    try:
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        target = QRectF(0, 0, image.width() / image.devicePixelRatio(), image.height() / image.devicePixelRatio())
        view.scene().render(painter, target, QRectF(0, 0, width, height),
                            Qt.AspectRatioMode.IgnoreAspectRatio)
    finally:
        painter.end()
    return image


def _encode_images(image, overview, mirror_lite, overview_lite):
    # 只在线程间传递绘制结束的 QImage，QPixmap、场景与控件都留在主线程。
    return (_jpeg(image, mirror_lite) if image is not None else None,
            _jpeg(overview, overview_lite) if overview is not None else None)


class PhoneMirror(QObject):
    changed = Signal()
    _encoded = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.bus = LiveBus()
        self.server: MirrorServer | None = None
        self.error = ""
        self._map_view = None
        self._selected_map = None
        self._painted_objects = None
        self._painted_settings = None
        self._painted_follow_zoom = None
        self._battle_maps = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(_FRAME_INTERVAL_MS)
        self.timer.timeout.connect(self._tick)
        self._encoder = None
        self._pending = None
        self._encoded.connect(self._finish_frame, Qt.ConnectionType.QueuedConnection)

    @property
    def running(self) -> bool:
        return self.server is not None

    @property
    def local_url(self) -> str:
        if not self.server:
            return ""
        host = "127.0.0.1" if self.server.host in ("0.0.0.0", "localhost") else self.server.host
        return f"http://{host}:{self.server.bound_port}/"

    def urls(self) -> list[str]:
        if not self.server:
            return []
        host = self.server.host
        if host == "0.0.0.0":
            addresses = lan_addresses()
        elif host in ("127.0.0.1", "localhost"):
            addresses = []
        else:
            addresses = [host]
        return [f"http://{address}:{self.server.bound_port}/" for address in addresses]

    def start(self, port: int | None = None) -> bool:
        if self.running:
            return True
        cfg = self.window.cfg.web
        self.bus = LiveBus()
        server = MirrorServer(self.bus, host=cfg.host, port=cfg.port if port is None else port,
                              locale=language())
        try:
            server.start()
        except OSError as exc:
            self.error = tr('手机显示未能启动，端口可能已被占用：{0}', exc)
            self.changed.emit()
            return False
        self.server = server
        self.error = ""
        self.capture()
        self.timer.start()
        self.changed.emit()
        return True

    def stop(self) -> None:
        self.timer.stop()
        self._pending = None
        if self._encoder is not None:
            self._encoder.shutdown(wait=True, cancel_futures=True)
            self._encoder = None
        if self.server is not None:
            self.server.stop()
            self.server = None
            self.bus = LiveBus()
        if self._map_view is not None:
            self._map_view.close()
            self._map_view.deleteLater()
            self._map_view = self._selected_map = self._painted_objects = self._painted_settings = None
            self._painted_follow_zoom = None
            self._battle_maps = None
        self.changed.emit()

    def roster_summary(self) -> dict:
        roster = self.window.roster
        result = {side: [] for side in ("me", "friend", "enemy", "unknown")}
        for name in roster.display_names():
            side = roster.side_of(name)
            stats = roster.stats(name)
            status = stats.get("status", "unknown")
            result.get(side, result["unknown"]).append({
                "name": name, "display_name": short_name(name),
                "kills": int(stats.get("kill_count") or 0),
                "vehicle": "?" if status == "killed" else stats.get("current_vehicle") or "?",
                "vehicles": [{"vehicle": vehicle, "kills": kills}
                             for vehicle, kills in roster.kills_detail(name)],
                "search_text": " ".join(roster.vehicles(name)),
                "status": tr(STATUS_LABELS.get(status, status)),
                "status_key": status,
                "status_time": float(stats.get("status_time") or 0),
                "is_me": side == "me",
                "highlight_killer": (self.window.roster_panel.highlight_killers()
                                     and side != "me" and bool(stats.get("killed_me"))),
                "killed_me": int(stats.get("killed_me") or 0),
            })
        order = {key: i for i, key in enumerate(("alive", "killed", "unknown", "left"))}
        for rows in result.values():
            rows.sort(key=lambda row: (order.get(row["status_key"], 2), -row["kills"], row["name"].casefold()))
        return result

    def _select_view(self):
        window = self.window
        desktop = window.map_view
        maps = window._live_maps
        mode = window.ui_prefs.phone_map_mode
        if mode in ("follow", "adaptive") and (window._map_locked or
                (maps.current is None and window.ui_prefs.desktop_map_mode in ("follow", "adaptive"))):
            return desktop, window._scene, window._map_locked
        target = maps.select(mode, window._veh_kind)
        ground = maps.adaptive_ground(mode, target, window._veh_kind, window.roster)
        if (target is not None and not window._map_locked
                and (ground is not None) == desktop.adaptive.active
                and target is window._desktop_live_map and target.scene == window._scene):
            return desktop, target.scene, False
        if self._map_view is None:
            self._map_view = MapView(window)
            self._map_view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            self._map_view.resize(720, 720)
            self._map_view.show()
        view = self._map_view
        if target is None:
            if self._selected_map is not None and self._battle_maps is maps:
                self._selected_map.player_trails["phone"] = view.player_trail_snapshot()
            self._selected_map = self._painted_objects = None
            view.overlay.set_flight_active(False)
            view.set_scene_name(None)
            if view._scheme is not None:
                view.set_scheme(None)
            view.show_waiting_for_map(tr("等待本局所选地图 · 可在游戏内切图一次"))
            return view, None, False

        changed = self._selected_map is not target or self._battle_maps is not maps
        if changed:
            if self._selected_map is not None and self._battle_maps is maps:
                self._selected_map.player_trails["phone"] = view.player_trail_snapshot()
            self._selected_map = target
            self._battle_maps = maps
            self._painted_objects = None
            view.on_reconnect()
            view.set_scene_name(target.scene)
            view.load_image(target.image, new_scene=True, map_info=target.info, public_level=target.public_level)
            view.user_adjusted_view()
            view.fit_whole_map()
            view.restore_player_trail(target.player_trails.get("phone"))
            schemes = load_schemes(window.data_root, target.scene)
            task_ids = target.task.ids if target.task else set()
            scheme = next((item for item in schemes if task_ids.intersection(item.task_ids)), None)
            view.set_scheme(scheme or next((item for item in schemes if not item.task_ids), None))
        task = target.task
        view.set_zone_respawn_seconds(respawn_seconds_for_source(getattr(task, "source", None)))
        view.set_spawn_areas(task.spawn_areas if task else (), task.spawn_bounds if task else None)

        # The independent preview mirrors the desktop display mode, including
        # Follow Player and its zoom. Settings are copied, never assigned back.
        settings = replace(desktop.settings, follow_player=desktop.follow_active)
        options_changed = settings != self._painted_settings
        zoom_changed = desktop.follow_zoom != self._painted_follow_zoom
        if options_changed:
            self._painted_settings = settings
            view.settings = settings
        if zoom_changed:
            self._painted_follow_zoom = desktop.follow_zoom
            view.set_follow_zoom(desktop.follow_zoom)
        view.set_fixed_crop(desktop.fixed_crop)
        view.set_map_info(target.info)
        if changed or options_changed:
            view.set_follow_player(settings.follow_player)
        was_adaptive = view.adaptive.active
        view.adaptive.configure(target, ground)
        view.set_aircraft_active(window._veh_kind == "air")
        view.set_overlay_items(desktop.overlay_items())
        view.overlay.set_aircraft_tilt(desktop.overlay.aircraft_tilt)
        flight_active = window._veh_kind == "air"
        view.overlay.set_flight_active(flight_active)
        view.set_online(getattr(window, "_online", False))
        if flight_active and desktop.overlay._att is not view.overlay._att:
            view.set_attitude(desktop.overlay._att)
        if flight_active and desktop.overlay._st is not view.overlay._st:
            view.set_telemetry(desktop.overlay._st)

        now = window._clock()
        native = target is maps.current
        objects = window._game_objects if native else maps.checked_objects
        captured_at = window._game_objects_at if native else maps.checked_at
        if now - captured_at > LIVE_FRAME_SEC or (native and window._game_objects_map is not target):
            objects = None
        if changed or options_changed or was_adaptive != view.adaptive.active or objects is not self._painted_objects:
            record_tracks = objects is not self._painted_objects or (not was_adaptive and view.adaptive.active)
            self._painted_objects = objects
            if objects:
                frame = objects if native else maps.projected(target, now, LIVE_FRAME_SEC)
                if frame == []:
                    view.clear_objects()
                else:
                    view.set_map_objects(frame or [], record_tracks=record_tracks, ground_battle=maps.ground_battle)
            else:
                view.clear_objects(keep_zone_ghosts=True)
                view.set_map_objects([], record_tracks=False)
        return view, target.scene, False

    def _tick(self) -> None:
        if not self.server or self._pending is not None:
            return
        mirror, overview, battle = self.bus.frame_demand()
        if not mirror and not overview:
            self.bus.release_idle_frames()
            return
        self._capture(mirror, overview, battle, background=True)

    def _finish_frame(self, future) -> None:
        if self._pending is None or self._pending[0] is not future:
            return
        _, battle, metadata = self._pending
        self._pending = None
        try:
            jpeg, overview = future.result()
            mirror, full, current = self.bus.frame_demand()
            if current != battle or not (mirror or full) or metadata is None:
                return
            self.bus.publish_frame(jpeg, overview=overview, **metadata)
        except Exception:
            log.exception("手机画面编码失败")

    def capture(self) -> None:
        """启动和手动切换地图时立即更新，同时作废上一张尚在压缩的画面。"""
        if not self.server:
            return
        if self._pending is not None:
            future, battle, _ = self._pending
            self._pending = (future, battle, None)
        mirror, overview, battle = self.bus.frame_demand()
        self._capture(mirror or not overview, overview, battle, background=False)

    def _capture(self, mirror, full, battle, *, background):
        try:
            window = self.window
            view, scene, planning = self._select_view()
            overview_lite = self.bus.lite_stream(overview=True)
            mirror_lite = self.bus.lite_stream(overview=False) if mirror else overview_lite
            image = None
            if mirror or view._base is None:
                image = _mirror_image(view, mirror_lite)
            online = bool(getattr(window, "_online", False))
            target = window._desktop_live_map if view is window.map_view else self._selected_map
            captured_at = (window._live_maps.checked_at if target is not window._live_maps.current
                           else window._game_objects_at)
            stale = bool(view._objs_stale or not view._last_objs or not online or
                         window._clock() - captured_at > LIVE_FRAME_SEC)
            overview = player = None
            if full and view._base is not None:
                overview = _overview(view, overview_lite)
                # 使用所选底图上的投影位置，部署、空帧和离线规划时不追踪旧坐标。
                p = view._player_obj
                if (not planning and not stale and p is not None and p.x is not None and p.y is not None
                        and 0 <= p.x <= 1 and 0 <= p.y <= 1):
                    player = (p.x, p.y)
            size = image if image is not None else overview
            metadata = dict(
                scene=scene, player=player, scene_label=map_name(scene) if scene else None,
                online=online, stale=stale, message=view.banner_text(), planning=planning,
                map_hint=window.map_data_hint if not planning and view._base is not None else "",
                width=size.width(), height=size.height(), has_map=view._base is not None,
                roster=self.roster_summary(), roster_options={
                    "hide_left": window.roster_panel.alive_only(),
                    "highlight_killers": window.roster_panel.highlight_killers(),
                })
            if background:
                if self._encoder is None:
                    self._encoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="phone-jpeg")
                future = self._encoder.submit(_encode_images, image, overview, mirror_lite, overview_lite)
                self._pending = (future, battle, metadata)
                future.add_done_callback(self._encoded.emit)
            else:
                jpeg, full_jpeg = _encode_images(image, overview, mirror_lite, overview_lite)
                self.bus.publish_frame(jpeg, overview=full_jpeg, **metadata)
        except Exception:
            log.exception("手机镜像采样失败")
