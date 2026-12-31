"""可选的联网玩家评分：用 ThunderSkill 公开 JSON 查询本局识别到的玩家，显示为 S/A/B/C。

默认关闭。开启后，本局名单里的昵称（去掉联队前缀）会逐个发送到 thunderskill.com 查询。
查询结果只放在本局内存里，换局、清空名单、关闭开关或退出程序即丢弃，不写入磁盘。

ThunderSkill 不是官方接口，没有公开文档；这里只读 `stats.rank` 和各模式的效率/胜率/场次。
它的评级有七档（Terrible … Outstanding），按 `GRADE_BY_RANK` 归成四档字母。
日志只记录数量和状态，不记录昵称。
"""
from __future__ import annotations

from dataclasses import dataclass
import heapq
from itertools import count
import logging
import math
import re
import threading
import time
from typing import Iterable
from urllib.parse import quote

import httpx
from PySide6.QtCore import QThread, Signal

from ..i18n import tr
from .roster import player_key, split_clan

log = logging.getLogger(__name__)

RATING_URL = "https://thunderskill.com/en/stat/{nick}/export/json"
REQUEST_INTERVAL = 1.2        # 两次请求之间至少隔这么久（秒），一局三十来人约半分钟查完
RETRY_DELAY = 30.0            # 网络错误后推迟这么久再试
BLOCK_PAUSE = 300.0           # 被限流或弹出人机验证后暂停这么久
MAX_ATTEMPTS = 2              # 每人每局最多查几次

# ThunderSkill 七档评级 → 四档字母。键是去掉 "player"、转小写后的原文。
GRADE_BY_RANK = {
    "unique": "S", "outstanding": "S", "excellent": "S",
    "good": "A", "above average": "A",
    "average": "B",
    "bad": "C", "below average": "C", "terrible": "C",
}
MODE_LABELS = (("a", "街机"), ("r", "历史"), ("s", "全真"))


@dataclass(frozen=True)
class PlayerRating:
    nick: str
    state: str                 # ok：查到；missing：ThunderSkill 未收录；error：查询失败
    grade: str = ""            # S/A/B/C；未知评级为空
    rank: str = ""             # ThunderSkill 原文，例如 "Good player"
    updated: str = ""          # ThunderSkill 最后更新该玩家数据的时间
    modes: tuple[tuple[str, float, float, int], ...] = ()   # (模式, 效率%, 胜率%, 场次)
    detail: str = ""

    @property
    def badge(self) -> str:
        """区分未评级、找不到资料和请求失败，避免误认为低分。"""
        if self.state == "ok":
            return self.grade or tr("未评")
        if self.state == "missing":
            return "—"
        return "!"


def grade_for_rank(rank: str) -> str:
    key = " ".join((rank or "").casefold().replace("player", " ").split())
    return GRADE_BY_RANK.get(key, "")


_BOX_CLAN = re.compile(r"^[\u2500-\u257f]\S{1,24}[\u2500-\u257f]\s+")


def lookup_nick(display: str) -> str:
    """额外识别 HUD 里的框线联队装饰，保留大小写、平台符号和 # 编号。"""
    return _BOX_CLAN.sub("", split_clan(display)[1]).strip()


def _number(value) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def parse_rating(nick: str, payload) -> PlayerRating:
    stats = payload.get("stats") if isinstance(payload, dict) else None
    if not isinstance(stats, dict):
        raise ValueError("缺少 stats")
    if stats.get("nick") and str(stats["nick"]).strip().casefold() != nick.casefold():
        return PlayerRating(nick, "error", detail="返回的昵称不匹配")
    rank = str(stats.get("rank") or "").strip()
    modes = []
    for code, label in MODE_LABELS:
        mode = stats.get(code)
        if not isinstance(mode, dict):
            continue
        battles = int(_number(mode.get("mission")))
        if battles > 0:
            modes.append((label, _number(mode.get("kpd")), _number(mode.get("winrate")), battles))
    return PlayerRating(nick, "ok", grade_for_rank(rank), rank, str(stats.get("last_stat") or ""),
                        tuple(modes))


def classify_response(nick: str, response: httpx.Response) -> tuple[PlayerRating | None, float]:
    """把一次响应变成评分。返回 (评分, 需要暂停的秒数)；评分为 None 表示稍后重试。"""
    status = response.status_code
    if status == 404:
        return PlayerRating(nick, "missing", detail="ThunderSkill 未收录"), 0.0
    content_type = response.headers.get("content-type", "").lower()
    if status in (403, 429, 503) or (status == 200 and "json" not in content_type):
        return None, BLOCK_PAUSE                     # 限流或人机验证页
    if status != 200:
        return None, RETRY_DELAY
    try:
        return parse_rating(nick, response.json()), 0.0
    except (ValueError, TypeError):
        return PlayerRating(nick, "error", detail="返回内容无法识别"), 0.0


class PlayerRatingService(QThread):
    """后台串行查询；`reset()` 换代后旧结果和排队请求全部作废。"""

    rated = Signal(int, str, object)          # 代号, 玩家键, PlayerRating
    status_changed = Signal(int, str)         # 代号, 状态文字（空串表示正常）

    def __init__(self, parent=None, *, transport: httpx.BaseTransport | None = None,
                 user_agent: str = "WTMonitorTerminal", interval: float = REQUEST_INTERVAL):
        super().__init__(parent)
        self._condition = threading.Condition()
        # 按最早可查时间排序。只有服务端限流/验证才暂停整队。
        self._pending: list[tuple[float, int, int, str, str, int]] = []
        self._sequence = count()  # Windows 单调时钟可能连续读到相同值，保留入队顺序。
        self._queued: set[str] = set()
        self._results: dict[str, PlayerRating] = {}
        self._generation = 0
        self._stopping = False
        self._transport = transport
        self._user_agent = user_agent
        self._interval = float(interval)

    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    def reset(self) -> None:
        with self._condition:
            self._generation += 1
            self._pending.clear()
            self._queued.clear()
            self._results.clear()
            self._condition.notify_all()

    def request(self, names: Iterable[str]) -> int:
        """把还没查过的名字排进队列，返回新排入的人数。"""
        added = 0
        with self._condition:
            for display in names:
                key, nick = player_key(display), lookup_nick(display)
                if not key or not nick or key in self._queued:
                    continue
                self._queued.add(key)
                heapq.heappush(self._pending, (time.monotonic(), next(self._sequence),
                                               self._generation, key, nick, 1))
                added += 1
            if added:
                self._condition.notify_all()
        return added

    def rating(self, display: str) -> PlayerRating | None:
        with self._condition:
            return self._results.get(player_key(display))

    def progress(self) -> tuple[int, int]:
        """(已出结果人数, 本局已排队人数)。"""
        with self._condition:
            return len(self._results), len(self._queued)

    def summary(self) -> str:
        with self._condition:
            total = len(self._queued)
            results = tuple(self._results.values())
        if not total:
            return tr("等待识别玩家")
        graded = sum(bool(r.grade) for r in results)
        parts = [tr("已查 {0}/{1} 人", len(results), total), tr("有评级 {0}", graded)]
        for label, count in (
            ("未评 {0}", sum(r.state == "ok" and not r.grade for r in results)),
            ("查无资料 {0}", sum(r.state == "missing" for r in results)),
            ("失败 {0}", sum(r.state == "error" for r in results)),
        ):
            if count:
                parts.append(tr(label, count))
        return " · ".join(parts)

    def stop(self) -> None:
        with self._condition:
            self._stopping = True
            self._pending.clear()
            self._condition.notify_all()

    def run(self) -> None:
        threading.current_thread().name = "wt-rating"
        client = None
        next_request = 0.0
        try:
            while True:
                with self._condition:
                    while not self._stopping:
                        if not self._pending:
                            self._condition.wait()
                            continue
                        delay = max(self._pending[0][0], next_request) - time.monotonic()
                        if delay <= 0:
                            _, _, epoch, key, nick, attempt = heapq.heappop(self._pending)
                            break
                        self._condition.wait(timeout=delay)
                    else:
                        return
                next_request = time.monotonic() + self._interval
                pause = 0.0
                try:
                    if client is None:
                        client = httpx.Client(timeout=httpx.Timeout(6.0, connect=3.0),
                                              headers={"User-Agent": self._user_agent},
                                              transport=self._transport, follow_redirects=False)
                    response = client.get(RATING_URL.format(nick=quote(nick, safe="")))
                    rating, pause = classify_response(nick, response)
                except Exception:
                    # 异常代理（httpx.InvalidURL 等）、传输错误或异常响应都不能让后台线程退出。
                    rating, pause = None, RETRY_DELAY
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                        client = None
                if pause >= BLOCK_PAUSE:
                    next_request = max(next_request, time.monotonic() + pause)
                    log.info("联网评分：ThunderSkill 暂时拒绝查询，%d 秒后重试", int(pause))
                    self.status_changed.emit(epoch, "ThunderSkill 暂时拒绝查询，稍后重试")
                else:
                    self.status_changed.emit(epoch, "")
                if rating is None:
                    if attempt < MAX_ATTEMPTS:
                        with self._condition:
                            if epoch == self._generation and not self._stopping:
                                heapq.heappush(self._pending, (time.monotonic() + pause, next(self._sequence),
                                                               epoch, key, nick, attempt + 1))
                        continue
                    rating = PlayerRating(nick, "error", detail="查询失败")
                with self._condition:
                    if epoch != self._generation or self._stopping:
                        continue
                    self._results[key] = rating
                self.rated.emit(epoch, key, rating)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass


def rating_tooltip(rating: PlayerRating | None) -> str:
    """名单悬停提示里追加的评分说明。"""
    if rating is None:
        return tr("联网评分：查询中")
    if rating.state == "missing":
        return tr("联网评分：ThunderSkill 未找到该昵称（404）")
    if rating.state == "error":
        return tr("联网评分：{0}", tr(rating.detail or "查询失败"))
    lines = [tr("联网评分：{0}（ThunderSkill：{1}）", rating.badge, rating.rank or tr("无评级"))]
    if not rating.grade:
        if not rating.rank or rating.rank.casefold() == "does not play":
            lines.append(tr("该档案没有有效评级"))
        else:
            lines.append(tr("暂时无法识别该评级"))
    for label, efficiency, winrate, battles in rating.modes:
        lines.append(tr("  {0}：效率 {1:.1f}% · 胜率 {2:.1f}% · {3} 场", tr(label), efficiency, winrate, battles))
    if rating.updated:
        lines.append(tr("  数据更新于 {0}", rating.updated[:10]))
    return "\n".join(lines)
