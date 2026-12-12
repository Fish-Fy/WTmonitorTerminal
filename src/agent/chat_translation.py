"""Bounded, opt-in cloud translation of game chat. Chat content stays in memory."""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import html
import logging
import re
import threading
import time
import unicodedata

import httpx
from PySide6.QtCore import QThread, Signal
from .translation_services import PROVIDERS, PRIORITY, TranslationError, translate_text, translation_response

log = logging.getLogger(__name__)


def clean_chat(text: str) -> str:
    text = html.unescape(re.sub(r"</?color(?:=[^>]*)?>", "", text, flags=re.I))
    return "".join(c for c in text if unicodedata.category(c) != "Cf").strip()


def needs_translation(text: str) -> bool:
    text = re.sub(r"\[[a-z]\d{1,3}\]", "", text, flags=re.I)
    # Han-only and Chinese chat are already readable. Kana/Hangul distinguish
    # Japanese/Korean messages which may also contain Han characters.
    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
        return True
    if re.search(r"[\u3400-\u9fff\U00020000-\U0003134f]", text):
        return False
    return any(c.isalpha() for c in text)


@dataclass(frozen=True)
class ChatMessage:
    id: int
    sender: str
    text: str
    channel: str
    enemy: bool = False


def parse_chat(records) -> list[ChatMessage]:
    result = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or type(record.get("id")) is not int:
            continue
        text = clean_chat(str(record.get("msg") or ""))
        sender = clean_chat(str(record.get("sender") or ""))
        if text and sender:
            result.append(ChatMessage(record["id"], sender, text,
                                      clean_chat(str(record.get("mode") or "")), bool(record.get("enemy", False))))
    return result


TERMS = {"gg": "打得好／好局", "gl": "祝好运", "hf": "玩得开心", "gl hf": "祝好运，玩得开心",
         "nuke": "核弹", "tws": "边扫描边跟踪（TWS）", "cas": "近距空中支援（CAS）",
         "cap": "战斗空中巡逻（CAP）", "fox 1": "发射半主动雷达制导导弹（Fox 1）",
         "fox 2": "发射红外制导导弹（Fox 2）", "fox 3": "发射主动雷达制导导弹（Fox 3）"}


class ChatTranslator(QThread):
    translated = Signal(int, object, str)
    status_changed = Signal(int, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._condition = threading.Condition()
        self._pending = deque(maxlen=8)
        self._generation = 0
        self._stopping = False
    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    def reset(self) -> None:
        with self._condition:
            self._generation += 1
            self._pending.clear()
            self._condition.notify_all()

    def submit(self, message: ChatMessage) -> None:
        if not needs_translation(message.text):
            return
        with self._condition:
            self._pending.append((self._generation, time.monotonic(), message))
            self._condition.notify_all()

    def stop(self) -> None:
        with self._condition:
            self._stopping = True
            self._pending.clear()
            self._condition.notify_all()

    def run(self) -> None:
        threading.current_thread().name = "wt-translate"   # 日志里显示的线程名
        cache = OrderedDict()
        generation = -1
        available_after = {provider: 0.0 for provider in PRIORITY}
        next_request = {provider: 0.0 for provider in PRIORITY}
        client = None
        failing: set[str] = set()      # 已记过失败的服务，恢复时记一行
        try:
            while True:
                with self._condition:
                    while not self._pending and not self._stopping:
                        self._condition.wait()
                        if generation != self._generation:
                            cache.clear()
                            generation = self._generation
                    if self._stopping:
                        return
                    epoch, created, message = self._pending.popleft()
                if epoch != self.generation or time.monotonic() - created > 20:
                    continue
                if generation != epoch:
                    generation = epoch
                    cache.clear()
                key = message.text
                local = TERMS.get(key.lower().strip(" .!?"))
                translated, selected = (local, "") if local else cache.get(key, (None, ""))
                if not translated:
                    for provider in PRIORITY:
                        now = time.monotonic()
                        if epoch != self.generation or now - created > 20:
                            break
                        if now < available_after[provider]:
                            continue
                        if len(key.encode("utf-8")) > (500 if provider == "mymemory" else 3000):
                            continue
                        with self._condition:
                            self._condition.wait_for(
                                lambda: self._stopping or epoch != self._generation,
                                timeout=max(0.0, next_request[provider] - now))
                            if self._stopping:
                                return
                        if epoch != self.generation or time.monotonic() - created > 20:
                            break
                        self.status_changed.emit(epoch, "正在翻译 · {0}", provider)
                        try:
                            if client is None:
                                client = httpx.Client(timeout=httpx.Timeout(4.0, connect=2.0),
                                                      headers={"User-Agent": "WTMonitorTerminal/9.9.9"})
                            next_request[provider] = time.monotonic() + (2.0 if provider == "deepl" else 1.0)
                            text, detected = translate_text(client, provider, key)
                            if detected.lower().startswith("zh"):
                                # The service identified a Chinese message missed by the local filter.
                                break
                            translated = clean_chat(text)
                            if not translated:
                                raise TranslationError("翻译服务返回空内容")
                            selected = provider
                            if provider in failing:
                                failing.discard(provider)
                                log.info("翻译服务恢复: %s", provider)
                            for term in ("tws", "cas", "fox 1", "fox 2", "fox 3"):
                                if re.search(r"\b" + re.escape(term) + r"\b", key, re.I):
                                    translated += " · " + TERMS[term]
                            cache[key] = (translated, selected)
                            if len(cache) > 128:
                                cache.popitem(last=False)
                            break
                        except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError, KeyError,
                                TranslationError) as error:
                            limited = isinstance(error, TranslationError) or (
                                isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (403, 429))
                            available_after[provider] = time.monotonic() + (300 if limited else 30)
                            failing.add(provider)
                            # 只记服务名/错误类型/状态码：异常文本和请求地址里带聊天原文，不能进日志
                            status = (error.response.status_code
                                      if isinstance(error, httpx.HTTPStatusError) else None)
                            if isinstance(error, TranslationError):
                                reason = str(error)        # 自定义提示，不含原文
                            elif isinstance(error, httpx.HTTPError):
                                reason = ""
                            else:
                                reason = "返回内容格式不对，接口可能已变"
                            log.warning("翻译失败: %s %s%s%s，暂停 %d 秒", provider, type(error).__name__,
                                        f" HTTP {status}" if status else "", f"（{reason}）" if reason else "",
                                        300 if limited else 30)
                    if not translated:
                        self.status_changed.emit(epoch, "翻译暂不可用，稍后自动恢复", "")
                        continue
                if epoch == self.generation and time.monotonic() - created <= 20:
                    self.translated.emit(epoch, message, translated)
                    status = "免费翻译已就绪 · {0}" if selected else "本地术语解释已就绪"
                    self.status_changed.emit(epoch, status, selected)
        finally:
            if client is not None:
                client.close()
