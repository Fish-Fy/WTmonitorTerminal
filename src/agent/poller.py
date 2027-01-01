"""后台轮询线程: 在独立 QThread 内跑 asyncio 事件循环, 通过 Qt 信号投递结果到 UI 线程。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx
from PySide6.QtCore import QThread, Signal

from ..config import Config
from ..diagnostics import host_label
from .client import WTClient, detect_port
from .chat_translation import parse_chat
from .mission import extract_scene_name
from .mapinfo import MapInfo
from .mapobj import parse_map_objects, MapObj
from .live_maps import HUD_MAP, map_geometry
from .battle import DEFAULT_OFFLINE_GRACE
from .hudmsg import parse_hudmsg, HudEvent
from .telemetry import indicator_vehicle_type, parse_indicators


log = logging.getLogger(__name__)

# 停止轮询的唤醒粒度(秒): 退出延迟上界, 同时是 stop() 后 wait() 的经验耗时上限
_STOP_TICK = 0.2
# 离线探活: 周期与单次超时。实测本机 127.0.0.1 无监听时一次 TCP 连接要约 2s 才失败,
# 若按 20Hz/10Hz/2Hz/1Hz 对死端口扇出请求, stop() 要到 ~10s 后才能退出, 故离线时降级探活。
_PROBE_PERIOD = 1.0
_PROBE_TIMEOUT = 0.4
_STATE_FAILURE_GRACE = 2.0
_STATE_RETRY_INTERVAL = 0.15
# 换了几何却收到上一张底图时，先等游戏更新图像。若确实共用底图，恢复对象后仍低频复查。
_SAME_IMAGE_GRACE_SEC = 3.0
_SAME_IMAGE_RECHECK_SEC = 5.0
_MAP_OBJECT_HZ = 8
MAP_REQUEST_GAP_SEC = 5.0  # 超过一次正常请求超时的间隔，停止沿用此前的缺失时长。
_SLOW_MAP_CACHE_MS = 200
# 刷新轮询线程时也共用一个写入者。后台只持有图像和路径，不持有 Qt 窗口或轮询线程。
_BASE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wt-map-cache")

_MAP_REASON_OFFLINE = "未连接"
_MAP_REASON_INVALID = "地图无效"
_MAP_REASON_BASE_NOT_READY = "底图未就绪"
_MAP_REASON_BASE_API_ERROR = "底图接口异常"
_MAP_OUTCOME_NOT_REQUESTED = "未请求"
_MAP_OUTCOME_EMPTY = "空响应"
_MAP_OUTCOME_EMPTY_PARSED = "解析为空"
_MAP_OUTCOME_ERROR = "异常"
_MAP_OUTCOME_DISCARDED = "跨图复核丢弃"
_MAP_OUTCOME_SENT = "已送出"


@dataclass(frozen=True, slots=True)
class MapObjectsSnapshot:
    """每轮对象请求的诊断快照；整体替换、不复用、不修改，供其他线程安全读取。"""
    at: float
    connected: bool
    map_ready: bool
    requested: bool
    not_requested_reason: str = ""
    outcome: str = ""
    raw_count: int = 0
    parsed_count: int = 0
    sent_count: int = 0
    base_rejected_size: tuple[int, int] | None = None
    missing_since: float | None = None


def report_poll_error(endpoint: str, error: BaseException) -> None:
    """轮询中单个接口失败时的统一日志出口：按错误类型分级，绝不静默吞掉。

    * 超时 / 连接断开：游戏加载、切场景时的正常抖动 → DEBUG（WT_DEBUG 或 logging.debug 打开才记）
    * 接口返回 HTTP 错误码 → WARNING
    * 返回内容解析失败、写缓存失败、代码 bug 等其他异常 → WARNING，附调用栈
    同一条消息一分钟内只记前 3 次（diagnostics 的防刷屏过滤），所以每轮都调用也不会刷屏。
    """
    if isinstance(error, httpx.TransportError):           # 含超时、连接被拒、连接中断
        log.debug("接口 %s 请求失败：%s", endpoint, type(error).__name__)
    elif isinstance(error, httpx.HTTPStatusError):
        log.warning("接口 %s 返回 HTTP %s", endpoint, error.response.status_code)
    else:
        log.warning("接口 %s 处理失败：%s: %s", endpoint, type(error).__name__, error,
                    exc_info=(type(error), error, error.__traceback__))


def _pseudo_scene(mi: MapInfo) -> str | None:
    # 几何缺损/坏值时不生成伪名：默认 (0, 0) 不是一张可换图、可入库的地图。
    if not mi.valid or not mi.scene_geometry_available:
        return None
    sig = ",".join(_quantize(v) for v in (*mi.grid_zero, *mi.grid_size))
    h = hashlib.md5(sig.encode()).hexdigest()[:8]
    return f"map_{h}"


def _map_generation(value) -> int | None:
    """map_generation 只接受有限数值；坏值当作未知，不能让轮询抛异常。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() else None
    except (TypeError, ValueError, OverflowError):
        return None


def _quantize(v: float) -> str:
    """量化到 2 位有效数字。

    实测同一张图跨局网格会漂(131072.0 vs 131144.09375, 约 0.05%): 逐位哈希会让同一张图
    拿到不同伪场景名, 标点方案就再也调不出来。2 位有效数字既吃掉漂移, 又仍能区分
    尺寸不同的地图(如 1850 vs 131072)。
    """
    return f"{float(v):.2g}"


def map_img_due(prev_gen: int | None, new_gen: int | None, have_img: bool,
                sig_changed: bool = False) -> bool:
    """是否该下载 /map.img。

    游戏自带前端的官方做法: /map.img 是 512² 的 JPEG(实测单次 375ms/347KB), 只有在
    map_info.map_generation 变化时才重新取; 服务端串行处理, 盲拉会把 /state、/mission.json
    拖到超时。还没拿到底图时按缺图处理(重试)。

    `sig_changed` = **地图几何签名变了**(空中大图 ↔ 地面小图是两张不同的图): 这时即使 gen 没变
    也必须重取。真机现象: 陆战里先开飞机拿到空中大图, 下次出击换回地面载具时 gen 不变,
    只按 gen 判断就一直停在大地图上回不去。
    """
    if sig_changed or not have_img:
        return True
    if new_gen is None:
        return False
    return prev_gen != new_gen


MIN_BASE_PX = 512     # 底图最小边长(真图实测 2048²/4096²; 缓存里混进过 4 张 128×128 的失败垃圾)


def base_img_ok(img) -> bool:
    """底图可用性校验: 空图 / 尺寸异常一律丢弃, 绝不缓存。

    128² 那种失败缓存一旦被当成底图, 归一化坐标照样映射到整图 ⇒ 地图被放大得面目全非,
    而且会被 ensure_base_cache 写进 data/maps/<scene>/base.png, 那张地图长期被污染。
    """
    try:
        if img is None or img.isNull():
            return False
        return img.width() >= MIN_BASE_PX and img.height() >= MIN_BASE_PX
    except Exception:
        return False


class _BaseJob:
    """一张待确认的底图。只在轮询线程复核地图后投递结果。"""

    def __init__(self, root, key, data, compare_with, allow_reuse):
        self.key = key
        self.data = data
        self.cancelled = threading.Event()
        self.future = _BASE_POOL.submit(self._load, root, compare_with, allow_reuse)

    def cancel(self):
        self.cancelled.set()
        self.future.cancel()

    def _load(self, root, compare_with, allow_reuse):
        from PySide6.QtGui import QImage
        from .map_identity import image_identity, same_map
        from .mapimg import ensure_base_cache

        img = QImage.fromData(self.data)
        if not base_img_ok(img):
            return img, None, False
        same = compare_with is not None and (
            self.data == compare_with or same_map(image_identity(compare_with), image_identity(self.data)))
        if same and not allow_reuse:
            return img, None, True
        started = perf_counter()
        actual = ensure_base_cache(root, self.key[0], self.data, cancel=self.cancelled).parent.name
        elapsed = (perf_counter() - started) * 1000
        if elapsed > _SLOW_MAP_CACHE_MS:
            log.info("后台底图入库耗时 %.0f ms（查重/合并）", elapsed)
        return img, actual, same


def dump_diagnostic(data_root: Path | str, scene: str | None,
                    mission: Any, map_info: Any) -> None:
    """把 /mission.json 与 /map_info.json 原文落一份到 data/diagnostic/, 用于确认真实地图名键名。

    只在场景判定发生变化时调用(每局每图一次), 失败必须静默: 诊断落盘不得影响主流程。
    """
    try:
        d = Path(data_root) / "diagnostic"
        d.mkdir(parents=True, exist_ok=True)
        payload = {
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scene_used": scene,
            "mission": mission,
            "map_info": map_info,
        }
        (d / "last_capture.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        log.debug("诊断落盘失败(忽略)", exc_info=True)


class Poller(QThread):
    connection_changed = Signal(bool)
    state_changed = Signal(dict)              # 原始 /state 全字段
    indicators_changed = Signal(object)       # 解析后的 Attitude(符号已按真机标定翻正) | None
    vehicle_type_changed = Signal(str)       # 有效战区内读到的明确载具型号，不含占位符
    vehicle_type_observed = Signal(str)      # 同型号跨局也必须送给按局处理的订阅者
    battle_state_changed = Signal(bool)       # map_info.valid 翻转: True=在对局里 False=离开/回大厅
    mission_status_changed = Signal(str)      # /mission.json 的总体状态（包括结算时的 success/fail）
    map_changed = Signal(object, object)      # (QImage, scene_name)
    map_info_changed = Signal(object)         # MapInfo
    scene_changed = Signal(object)            # scene_name
    map_objects_changed = Signal(list)        # list[MapObj]
    map_objects_frame = Signal(list, bool)    # 对跨图投影，标记对象前后几何已复核的帧
    hud_events_changed = Signal(list)         # list[HudEvent] (增量)
    chat_messages = Signal(int, list)
    radio_messages = Signal(list, object)

    def __init__(self, cfg: Config, data_root, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.data_root = data_root
        # 停止标志必须是线程安全对象: 早先用 asyncio.Event 从 UI 线程 set(),
        # 唤醒的是别的线程里的 future(未定义行为), 轮询循环收不到 -> 退出时
        # QThread 仍在跑, Qt 报 "Destroyed while thread is still running" 并 fast-fail。
        # 现在用 threading.Event, 由循环每 _STOP_TICK 秒自查一次。
        self._stop = threading.Event()
        self._port = detect_port(cfg.config_blk_path, cfg.port)
        self.chat_enabled = False
        self.chat_revision = 0
        # 增量游标: 刷新重连时由新线程接管旧线程的值, 免得本局历史被重播一遍
        self.resume_evt_id = 0
        self.resume_dmg_id = 0
        self.resume_chat_cursor = 0
        self._inherit_cursors = False
        self.map_objects_snapshot = MapObjectsSnapshot(
            at=time.monotonic(), connected=False, map_ready=False, requested=False,
            not_requested_reason=_MAP_REASON_OFFLINE, outcome=_MAP_OUTCOME_NOT_REQUESTED)

    def adopt_cursors(self, prev: "Poller") -> None:
        """接管上一个轮询线程的增量游标。只在线刷新用: 旧线程已经把这批事件发过 UI 了。"""
        self.resume_evt_id = int(getattr(prev, "resume_evt_id", 0) or 0)
        self.resume_dmg_id = int(getattr(prev, "resume_dmg_id", 0) or 0)
        self.resume_chat_cursor = int(getattr(prev, "resume_chat_cursor", 0) or 0)
        self._inherit_cursors = True

    def set_chat_enabled(self, enabled: bool) -> None:
        self.chat_enabled = bool(enabled)
        self.chat_revision += 1

    def stop(self) -> None:
        """可从任意线程调用, 包括 start() 之前。"""
        self._stop.set()

    async def _poll_loop(self) -> None:
        self._base_job: _BaseJob | None = None
        try:
            await self._poll()
        finally:
            self._discard_base()

    def _discard_base(self):
        if self._base_job is not None:
            self._base_job.cancel()
            self._base_job = None

    async def _poll(self) -> None:
        online = False
        last_scene: str | None = None
        last_map_info: MapInfo | None = None
        seen_event_ids: set[int] = set()
        dumped_once = False
        # 底图按 map_generation 取; mi_raw 缓存下来给场景判定复用, 不重复请求
        last_gen: int | None = None
        last_mission_status = ""
        last_sig: str | None = None         # 地图几何签名(空中↔地面是两张图), 变了就强制重取底图
        last_view = None
        seen_huds = set()
        checked_map_raw = None
        checked_map_at = float("-inf")
        last_image_data = b""
        pending_map = None
        same_image_since = 0.0
        recheck_image_at: float | None = None
        have_img = False
        map_ready = False                  # 对象必须归属到已确认的底图，换图下载失败时先等
        missing_key = None
        map_unready_reason = _MAP_REASON_OFFLINE
        rejected_base: tuple[int, int] | None = None
        mi_raw: dict[str, Any] = {}
        mi = MapInfo()                     # 本轮 /map_info 解析结果；取不到时保持无效默认值
        last_vehicle_type = ""
        # /hudmsg 是双游标增量接口(裸 GET 返回 400)
        last_evt_id = self.resume_evt_id
        last_dmg_id = self.resume_dmg_id
        state_failure_at = None
        offline_at = None
        chat_cursor = self.resume_chat_cursor
        chat_seeded = chat_cursor > 0
        chat_revision = -1
        next_chat = 0.0

        async with WTClient(self.cfg.host, self._port) as client:
            period_state = 1.0 / max(self.cfg.poll.state, 1)
            period_map = 1.0 / max(self.cfg.poll.map_img, 1)   # 这里是"核对 map_generation"的节奏
            period_mission = 1.0 / max(self.cfg.poll.mission, 1)
            period_mission_idle = 1.0 / max(self.cfg.poll.mission_idle, 1) if self.cfg.poll.mission_idle > 0 else 60.0
            period_objs = 1.0 / _MAP_OBJECT_HZ
            period_hud = 1.0 / 2.0    # /hudmsg 2Hz(带游标)
            period_ind = 1.0 / max(float(self.cfg.poll.indicators), 0.5)   # /indicators 姿态仪

            next_state = 0.0
            next_map = 0.0
            next_objs = 0.0
            next_hud = 0.0
            next_mission = 0.0
            next_probe = 0.0
            next_ind = 0.0
            cur_mission_period = period_mission

            while not self._stop.is_set():
                now = time.monotonic()
                self.heartbeat = now           # 运行中检查据此判断循环是否卡住

                # 离线降级: 只按 1Hz 发一次短超时探活, 不要对死端口扇出 5 路 2s 超时请求
                # (否则 stop() 要等一整轮才退出, 见 _PROBE_* 注释)。
                if not online:
                    if now < next_probe:
                        await asyncio.sleep(min(_STOP_TICK, next_probe - now))
                        continue
                    next_probe = now + _PROBE_PERIOD
                    try:
                        st = await client.fetch_state(timeout=_PROBE_TIMEOUT)
                    except Exception:
                        continue
                    online = True
                    # 短时断连续用游标，避免旧 HUD 消息重播后被误判为新局。
                    # 接管游标后的首次连接不算"重新开始": 不许清零, 否则白接了
                    if ((offline_at is None and not self._inherit_cursors)
                            or (offline_at is not None and now - offline_at >= DEFAULT_OFFLINE_GRACE)):
                        last_evt_id = last_dmg_id = 0
                        seen_event_ids.clear()
                        last_mission_status = ""
                        chat_cursor = 0
                        chat_seeded = False
                        self.resume_evt_id = self.resume_dmg_id = self.resume_chat_cursor = 0
                    log.info("已连接游戏接口 %s:%s%s", host_label(self.cfg.host), self._port,
                             "（短暂断线后恢复）" if offline_at is not None and now - offline_at < DEFAULT_OFFLINE_GRACE else "")
                    offline_at = state_failure_at = None
                    self.connection_changed.emit(True)
                    if st:
                        self.state_changed.emit(st)
                    next_state = now + period_state
                    next_ind = next_map = next_objs = next_hud = next_mission = now
                    cur_mission_period = period_mission

                # /state 高频
                if now >= next_state:
                    next_state = now + period_state
                    try:
                        st = await client.fetch_state()
                        state_failure_at = None
                        if st:
                            self.state_changed.emit(st)
                    except Exception as error:
                        report_poll_error("/state", error)
                        failed_at = time.monotonic()
                        if state_failure_at is None:
                            state_failure_at = failed_at
                        if failed_at - state_failure_at < _STATE_FAILURE_GRACE:
                            next_state = failed_at + _STATE_RETRY_INTERVAL
                            await asyncio.sleep(_STATE_RETRY_INTERVAL)
                            continue
                        online = False
                        offline_at = failed_at
                        log.info("游戏接口无响应，转为离线探测（游戏关闭、回到桌面或接口卡顿）")
                        have_img = False       # 掉线/重开后底图与 gen 都不能信, 下一轮重新取
                        self._discard_base()
                        map_ready = False
                        map_unready_reason = _MAP_REASON_OFFLINE
                        rejected_base = None
                        mi_raw = {}
                        mi = MapInfo()
                        last_gen = None
                        seen_huds.clear()
                        checked_map_raw = None
                        self._set_map_objects_snapshot(
                            at=failed_at, connected=False, map_ready=False, requested=False,
                            reason=_MAP_REASON_OFFLINE, outcome=_MAP_OUTCOME_NOT_REQUESTED)
                        self.connection_changed.emit(False)
                        self._emit_map_objects([], False)
                        continue                  # 掉线后马上回到短超时探活，不继续扇出请求

                # /indicators 姿态仪数据源(~1.1KB): 解析后发 Attitude, 符号按 config.attitude 翻正
                if self._stop.is_set():
                    break
                vehicle_type = ""
                if now >= next_ind:
                    next_ind = now + period_ind
                    try:
                        at = self.cfg.attitude
                        indicators = await client.fetch_indicators()
                        vehicle_type = indicator_vehicle_type(indicators)
                        self.indicators_changed.emit(
                            parse_indicators(indicators,
                                             invert_pitch=at.invert_pitch, invert_roll=at.invert_roll))
                    except Exception as error:
                        report_poll_error("/indicators", error)
                        self.indicators_changed.emit(None)

                # 中途止血: 各请求本身带超时, 越早发现停止信号退出越快
                if self._stop.is_set():
                    break

                # /map_info.json 提供底图版本号和几何；两者都能触发换图。
                # 入库完成后提前复核当前版本和几何，不等下一次低频检查，也不用旧帧确认新图。
                completed = self._base_job is not None and self._base_job.future.done()
                if now >= next_map or (completed and map_unready_reason != _MAP_REASON_BASE_API_ERROR):
                    next_map = now + period_map
                    map_ready = False
                    rejected_base = None
                    try:
                        # 双图模式下，上一帧末尾复核过的几何可作为下一帧的起点。
                        raw = (checked_map_raw if not completed and checked_map_raw is not None
                               and now - checked_map_at <= period_objs else await client.fetch_map_info())
                        checked_map_raw = None
                        mi_raw = raw if isinstance(raw, dict) else {}
                        mi = MapInfo.from_dict(raw)
                        # 每轮都报 valid: 主窗口要判断"持续 false 多久"才能区分真离开与瞬时抖动
                        self.battle_state_changed.emit(bool(mi.valid))
                        sig = _pseudo_scene(mi)
                        scene_ready = sig is not None
                        if scene_ready and mi != last_map_info:
                            last_map_info = mi
                            self.map_info_changed.emit(mi)
                        # 几何签名变化 = 空中大图 ↔ 地面小图 换了张图, gen 不变也得重取(修 K-4)
                        gen = _map_generation(mi_raw.get("map_generation"))
                        view = (mi.hud_type, map_geometry(mi))
                        sig_changed = last_sig is not None and (sig != last_sig or view != last_view)
                        map_key = (sig, gen, view)
                        if self._base_job is not None and self._base_job.key != map_key:
                            self._discard_base()
                        if scene_ready and pending_map != map_key:
                            pending_map = None
                            recheck_image_at = None
                        if not mi.valid:
                            have_img = False
                            seen_huds.clear()
                        elif scene_ready and mi.hud_type in HUD_MAP:
                            seen_huds.add(mi.hud_type)
                        recheck = scene_ready and recheck_image_at is not None and now >= recheck_image_at
                        if recheck:
                            recheck_image_at = now + _SAME_IMAGE_RECHECK_SEC
                        if (self._base_job is None and scene_ready and
                                (recheck or map_img_due(last_gen, gen, have_img, sig_changed))):
                            data = await client.fetch_map_img_bytes(gen)
                            if data and not self._stop.is_set():
                                compare = last_image_data if sig_changed or pending_map is not None else None
                                reuse = (pending_map is not None and (sig_changed or not have_img)
                                         and now - same_image_since >= _SAME_IMAGE_GRACE_SEC)
                                self._base_job = _BaseJob(self.data_root, map_key, data, compare, reuse)
                        if self._base_job is not None and self._base_job.future.done():
                            job, self._base_job = self._base_job, None
                            img, actual, same_base = job.future.result()
                            if self._stop.is_set():
                                break
                            if same_base and pending_map is None:
                                pending_map = map_key
                                same_image_since = now
                            if actual is not None:
                                log.info("底图切换：%s（hud=%s, gen=%s）", actual, mi.hud_type, gen)
                                self.scene_changed.emit(actual)
                                self.map_changed.emit(img, actual)
                                have_img = True
                                last_gen, last_sig, last_image_data = gen, sig, job.data
                                last_view = view
                                if same_base:
                                    recheck_image_at = now + _SAME_IMAGE_RECHECK_SEC
                                else:
                                    pending_map = None
                                    recheck_image_at = None
                            elif not same_base:
                                rejected_base = (img.width(), img.height())
                                log.warning("底图尺寸异常(%sx%s), 丢弃且不缓存", *rejected_base)
                        map_ready = bool(self._base_job is None and scene_ready and have_img and last_sig == sig
                                         and last_gen == gen and last_view == view)
                        if map_ready:
                            map_unready_reason = ""
                        elif not scene_ready or not mi.valid:
                            map_unready_reason = _MAP_REASON_INVALID
                        else:
                            map_unready_reason = _MAP_REASON_BASE_NOT_READY
                    except Exception as error:
                        report_poll_error("/map_info.json + /map.img + 底图入库", error)
                        map_unready_reason = _MAP_REASON_BASE_API_ERROR

                if mi.valid and vehicle_type:
                    self.vehicle_type_observed.emit(vehicle_type)
                    if vehicle_type != last_vehicle_type:
                        last_vehicle_type = vehicle_type
                        self.vehicle_type_changed.emit(vehicle_type)

                # 先确认底图，再送这一轮的对象；否则起飞时的跑道会写到上一张陆战小图。
                if self._stop.is_set():
                    break
                if now >= next_objs:
                    next_objs = now + period_objs
                    if not map_ready:
                        missing_key = None
                        self._set_map_objects_snapshot(
                            at=now, connected=True, map_ready=False, requested=False,
                            reason=map_unready_reason or _MAP_REASON_BASE_NOT_READY,
                            outcome=_MAP_OUTCOME_NOT_REQUESTED,
                            base_rejected_size=rejected_base)
                        self._emit_map_objects([], False)
                    else:
                        raw_count = parsed_count = sent_count = 0
                        outcome = ""
                        unavailable = False
                        try:
                            raw = await client.fetch_map_objects()
                            if not isinstance(raw, list):
                                raise ValueError(
                                    f"/map_obj.json 返回非列表 JSON: {type(raw).__name__}")
                            raw_count = len(raw)
                            objs = parse_map_objects(raw)
                            parsed_count = len(objs)
                            checked = bool(map_ready and len(seen_huds) < 2)
                            if objs and not checked:
                                after_raw = await client.fetch_map_info()
                                after = MapInfo.from_dict(after_raw)
                                checked = (_pseudo_scene(after) == sig
                                           and after.hud_type == mi.hud_type
                                           and after.map_generation == mi.map_generation
                                           and map_geometry(after) == view[1])
                                if checked:
                                    checked_map_raw = after_raw
                                    checked_map_at = now
                                else:
                                    objs = []
                                    map_ready = False
                                    map_unready_reason = _MAP_REASON_BASE_NOT_READY
                                    checked_map_raw = None
                                    next_map = 0
                                    outcome = _MAP_OUTCOME_DISCARDED
                            if not outcome:
                                if raw_count == 0:
                                    outcome = _MAP_OUTCOME_EMPTY
                                elif parsed_count == 0:
                                    outcome = _MAP_OUTCOME_EMPTY_PARSED
                                else:
                                    outcome = _MAP_OUTCOME_SENT
                            sent_count = len(objs)
                            self._emit_map_objects(objs, checked)
                        except Exception as error:
                            report_poll_error("/map_obj.json", error)
                            # 已有对象时失败的是跨图几何复核，不是对象请求。
                            unavailable = raw_count == 0 and isinstance(error, (httpx.HTTPError, TimeoutError))
                            checked_map_raw = None
                            sent_count = 0
                            outcome = _MAP_OUTCOME_ERROR
                            self._emit_map_objects([], False)
                        # 只统计同一张已就绪底图上连续的空响应或请求失败。
                        # 切图丢帧、解析失败和长时间暂停不能算作游戏停发对象。
                        previous = self.map_objects_snapshot
                        missing_since = None
                        if map_ready and (outcome == _MAP_OUTCOME_EMPTY or unavailable):
                            missing_since = now
                            if (missing_key == map_key and previous.missing_since is not None
                                    and now - previous.at <= MAP_REQUEST_GAP_SEC):
                                missing_since = previous.missing_since
                            missing_key = map_key
                        self._set_map_objects_snapshot(
                            at=now, connected=True, map_ready=map_ready, requested=True,
                            outcome=outcome, raw_count=raw_count,
                            parsed_count=parsed_count, sent_count=sent_count, missing_since=missing_since)

                # /hudmsg 2Hz: 带 lastEvt/lastDmg 游标向服务端要增量
                if self._stop.is_set():
                    break
                new: list[HudEvent] = []
                if now >= next_hud:
                    next_hud = now + period_hud
                    try:
                        raw_hud = await client.fetch_hudmsg(last_evt=last_evt_id, last_dmg=last_dmg_id)
                        evs = parse_hudmsg(raw_hud)
                        # 两路消息分别拉取，跨路按全局 ID 归并。旧游标以下的尾包即使重发也不送 UI。
                        for e in sorted(evs, key=lambda event: event.id):
                            cursor = last_evt_id if e.stream == "events" else last_dmg_id
                            if not e.id or e.id in seen_event_ids or (e.stream and e.id <= cursor):
                                continue
                            new.append(e)
                            seen_event_ids.add(e.id)
                        last_evt_id = max(last_evt_id, max((e.id for e in evs if e.stream == "events"), default=0))
                        last_dmg_id = max(last_dmg_id, max((e.id for e in evs if e.stream == "damage"), default=0))
                        self.resume_evt_id, self.resume_dmg_id = last_evt_id, last_dmg_id
                        # 防止集合无限增长: 仅保留最近 400 条
                        if len(seen_event_ids) > 400:
                            seen_event_ids = set(sorted(seen_event_ids)[-400:])
                    except Exception as error:
                        report_poll_error("/hudmsg", error)
                    # 先把这批战报送出去, 再让后面的停止检查决定是否 break:
                    # 刷新时 stop() 可能正好落在两次 await 之间, 此时游标已经前移,
                    # 若在 emit 之前 break, 这几条就永远拉不回来了(新线程从游标之后开始)。
                    if new:
                        self.hud_events_changed.emit(new)
                        new = []      # 不能 clear(): 队列里的信号还拿着同一个 list

                # /mission.json 低频(用上面缓存的 map_info 判场景, 不再重复请求)
                if self._stop.is_set():
                    break
                if now >= next_mission:
                    next_mission = now + cur_mission_period
                    try:
                        m = await client.fetch_mission()
                        status = str(m.get("status") or "").strip().lower() if isinstance(m, dict) else ""
                        if status and status != last_mission_status:
                            last_mission_status = status
                            log.info("对局状态：%s", status)
                            self.mission_status_changed.emit(status)
                        scene = extract_scene_name(m, mi_raw)
                        if not scene and mi_raw:
                            scene = _pseudo_scene(MapInfo.from_dict(mi_raw))
                        # 场景判定变化(或首次拿到数据)时留一份原文, 便于确认真实地图名键名
                        if scene != last_scene or not dumped_once:
                            dumped_once = True
                            dump_diagnostic(self.data_root, scene, m, mi_raw)
                        if scene and scene != last_scene:
                            last_scene = scene
                            cur_mission_period = period_mission_idle
                            # 换图不清游标: 同一客户端会话里 hudmsg 的 id 单调递增, 清了会把整段缓冲重收一遍
                            # （重复面板行 + 重复告警）。游标与去重集只在「重连」时归零, 见上面探活分支。
                            # 只有底图经内容匹配确认后的真实缓存名才能发给 UI。
                            # 几何伪名不能覆盖已经识别出的人工命名地图。
                    except Exception as error:
                        report_poll_error("/mission.json", error)

                if chat_revision != self.chat_revision:
                    chat_revision = self.chat_revision
                if (not self._stop.is_set() and now >= next_chat
                        and mi.valid and last_mission_status in ("running", "in_progress")):
                    next_chat = now + 1.0
                    try:
                        messages = parse_chat(await client.fetch_gamechat(chat_cursor))
                        fresh = [message for message in messages if message.id > chat_cursor]
                        chat_cursor = max(chat_cursor, max((m.id for m in messages), default=0))
                        self.resume_chat_cursor = chat_cursor
                        if chat_seeded and fresh:
                            self.radio_messages.emit(fresh, mi)
                            if self.chat_enabled:
                                self.chat_messages.emit(chat_revision, fresh)
                        chat_seeded = True
                    except Exception as error:
                        report_poll_error("/gamechat", error)

                upcoming = [v for v in (next_state, next_ind, next_objs, next_map, next_hud, next_mission) if v > 0]
                sleep_for = max(0.0, min(upcoming) - time.monotonic()) if upcoming else 0.05
                # 分片短睡: 每片醒来自查停止标志, stop() 后最迟约 _STOP_TICK 秒退出循环
                await asyncio.sleep(min(sleep_for, _STOP_TICK))

    def _set_map_objects_snapshot(self, *, at: float, connected: bool, map_ready: bool,
                                  requested: bool, reason: str = "", outcome: str = "",
                                  raw_count: int = 0, parsed_count: int = 0, sent_count: int = 0,
                                  base_rejected_size: tuple[int, int] | None = None,
                                  missing_since: float | None = None) -> None:
        # 整对象赋值：快照不可变，界面线程读到的一定是完整的一轮结果。
        self.map_objects_snapshot = MapObjectsSnapshot(
            at=at, connected=connected, map_ready=map_ready, requested=requested,
            not_requested_reason=reason, outcome=outcome,
            raw_count=raw_count, parsed_count=parsed_count, sent_count=sent_count,
            base_rejected_size=base_rejected_size, missing_since=missing_since)

    def _emit_map_objects(self, objects, checked):
        self.map_objects_changed.emit(objects)
        self.map_objects_frame.emit(objects, checked)

    def run(self) -> None:
        threading.current_thread().name = "wt-poller"      # 日志里显示的线程名
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._poll_loop())
        except Exception:
            log.exception("轮询线程崩溃，实时数据将停止更新，需要重启程序")
        finally:
            loop.close()
