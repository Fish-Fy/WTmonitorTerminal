"""Temporary radio callouts positioned using the grid of the received message."""
from dataclasses import dataclass
import math
import re

from .live_maps import map_geometry


@dataclass(frozen=True)
class RadioAlert:
    kind: str
    started: float
    expires: float
    bounds: tuple | None = None
    bearing: float | None = None


class RadioAlerts:
    def __init__(self):
        self.alerts = []
        self._seen = set()

    def clear(self):
        self.alerts.clear()
        self._seen.clear()

    def active(self, now):
        self.alerts[:] = [alert for alert in self.alerts if alert.expires > now]
        return self.alerts

    def receive(self, messages, info, now):
        self.active(now)
        for message in messages:
            if message.id in self._seen:
                continue
            self._seen.add(message.id)
            if len(self._seen) > 4096:
                self._seen = set(sorted(self._seen)[-2048:])
            if message.enemy:
                continue
            text = message.text.casefold()
            # Game localization source: lang.vromfs.bin_u/lang/ui.csv, voice_message_*.
            air = re.search(r"空中敌袭|空中敵襲|空袭警报|空襲警報|air\s+alert|воздушная\s+тревога|воздух!", text)
            if air:
                angle = re.search(r"(?:方位(?:角)?|azimuth|азимут)\s*[:：,，]?\s*(\d{1,3})(?!\d)", text)
                if angle and 0 <= int(angle[1]) <= 360:
                    self.alerts.append(RadioAlert("air", now, now + 30, bearing=int(angle[1]) % 360))
                continue
            if not re.search(r"注意.*(?:地图|地圖|坐标|座標|标识区域|標識區域)|"
                             r"attention\s+to\s+(?:the\s+)?(?:designated\s+)?(?:map|grid)|"
                             r"внимание\s+на\s+(?:карту|указанный\s+квадрат|обозначенный\s+сектор)", text):
                continue
            cell = re.search(r"[\[(（]\s*([a-z])\s*(\d{1,2})\s*[\])）]", text)
            if cell is None or map_geometry(info) is None:
                continue
            column, row = int(cell[2]) - 1, ord(cell[1]) - ord('a')
            width, height = info.grid_steps
            if not (all(math.isfinite(v) for v in info.grid_zero)
                    and all(math.isfinite(v) and v > 0 for v in (width, height, *info.grid_size))):
                continue
            if not (0 <= column < math.ceil(info.grid_size[0] / width)
                    and 0 <= row < math.ceil(info.grid_size[1] / height)):
                continue
            x = info.grid_zero[0] + column * width
            y = info.grid_zero[1] - row * height
            self.alerts.append(RadioAlert("ground", now, now + 10, (x, y, x + width, y - height)))
        self.alerts[:] = self.alerts[-48:]
