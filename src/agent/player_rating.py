"""可选的联网玩家评分：用 ThunderSkill 公开 JSON 查询本局识别到的玩家，显示为 S/A/B/C。

默认关闭。开启后，本局名单里的昵称（去掉联队前缀）会逐个发送到 thunderskill.com 查询。
查询结果只放在本局内存里，换局、清空名单、关闭开关或退出程序即丢弃，不写入磁盘。

ThunderSkill 不是官方接口，没有公开文档；这里只读 `stats.rank` 和各模式的效率/胜率/场次。
它的评级有七档（Terrible … Outstanding），按 `GRADE_BY_RANK` 归成四档字母。
日志只记录数量和状态，不记录昵称。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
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
    "outstanding": "S", "excellent": "S",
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
        """昵称后面显示的标记；查询失败时不显示。"""
        if self.state == "ok":
            return self.grade or "?"
        if self.state == "missing":
            return "—"
        return ""


def grade_for_rank(rank: str) -> str:
    key = " ".join((rank or "").casefold().replace("player", " ").split())
    return GRADE_BY_RANK.get(key, "")


def lookup_nick(display: str) -> str:
    """查询用的昵称：去掉联队前缀，保留昵称本身。"""
    return split_clan(display)[1].strip()


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_rating(nick: str, payload) -> PlayerRating:
    stats = payload.get("stats") if isinstance(payload, dict) else None
    if not isinstance(stats, dict):
        raise ValueError("缺少 stats")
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
    content_type = response.headers.get("content-type", "")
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
        self._pending: deque[tuple[int, str, str, int]] = deque()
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
                self._pending.append((self._generation, key, nick, 1))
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

    def stop(self) -> None:
        with self._condition:
            self._stopping = True
            self._pending.clear()
            self._condition.notify_all()

    def _wait(self, epoch: int, seconds: float) -> bool:
        """等待到时或被停止/换代；返回 False 表示应放弃这条请求。"""
        if seconds > 0:
            with self._condition:
                self._condition.wait_for(lambda: self._stopping or epoch != self._generation,
                                         timeout=seconds)
        with self._condition:
            return not self._stopping and epoch == self._generation

    def run(self) -> None:
        threading.current_thread().name = "wt-rating"
        client = None
        next_request = 0.0
        try:
            while True:
                with self._condition:
                    while not self._pending and not self._stopping:
                        self._condition.wait()
                    if self._stopping:
                        return
                    epoch, key, nick, attempt = self._pending.popleft()
                if not self._wait(epoch, next_request - time.monotonic()):
                    continue
                next_request = time.monotonic() + self._interval
                pause = 0.0
                try:
                    if client is None:
                        client = httpx.Client(timeout=httpx.Timeout(6.0, connect=3.0),
                                              headers={"User-Agent": self._user_agent},
                                              transport=self._transport, follow_redirects=False)
                    response = client.get(RATING_URL.format(nick=quote(nick, safe="")))
                    rating, pause = classify_response(nick, response)
                except httpx.HTTPError:
                    rating, pause = None, RETRY_DELAY
                if pause:
                    next_request = max(next_request, time.monotonic() + pause)
                    if pause >= BLOCK_PAUSE:
                        log.info("联网评分：ThunderSkill 暂时拒绝查询，%d 秒后重试", int(pause))
                        self.status_changed.emit(epoch, "ThunderSkill 暂时拒绝查询，稍后重试")
                if rating is None:
                    if attempt < MAX_ATTEMPTS:
                        with self._condition:
                            if epoch == self._generation:
                                self._pending.append((epoch, key, nick, attempt + 1))
                        continue
                    rating = PlayerRating(nick, "error", detail="查询失败")
                elif pause == 0.0:
                    self.status_changed.emit(epoch, "")
                with self._condition:
                    if epoch != self._generation:
                        continue
                    self._results[key] = rating
                self.rated.emit(epoch, key, rating)
        finally:
            if client is not None:
                client.close()


def rating_tooltip(rating: PlayerRating | None) -> str:
    """名单悬停提示里追加的评分说明。"""
    if rating is None:
        return tr("联网评分：查询中")
    if rating.state == "missing":
        return tr("联网评分：ThunderSkill 未收录该昵称")
    if rating.state == "error":
        return tr("联网评分：{0}", tr(rating.detail or "查询失败"))
    lines = [tr("联网评分：{0}（ThunderSkill：{1}）", rating.grade or "?", rating.rank or tr("无评级"))]
    for label, efficiency, winrate, battles in rating.modes:
        lines.append(tr("  {0}：效率 {1:.1f}% · 胜率 {2:.1f}% · {3} 场", tr(label), efficiency, winrate, battles))
    if rating.updated:
        lines.append(tr("  数据更新于 {0}", rating.updated[:10]))
    return "\n".join(lines)
