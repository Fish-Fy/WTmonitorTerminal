"""HUD 载具名称匹配。保留原始播报，国别图标只在已确认的完整型号上互认。"""
from __future__ import annotations

from functools import lru_cache

from .hudmsg import clean_text

_MARKERS = frozenset("▄␗▀▂◄☆▃◔▅☨◊◘☢◐◌◍◢␙◥◗○⋠␠⛨◡◆\uf059")
TIGRIS = "it_pzkpfw_vi_ausf_e_tiger"
_ALIASES = {
    "◐虎": TIGRIS, "◔虎": TIGRIS,
    "◐虎式坦克 e 型": TIGRIS, "◔虎式坦克 e 型": TIGRIS,
    "tigris": TIGRIS,
    "豹 1a1a1/120": "germ_leopard_a1a1_120",
}


@lru_cache(maxsize=4096)
def vehicle_keys(vehicle: str | None) -> tuple[str, ...]:
    """先查完整名称，再兼容图标后的可选空格，最后尝试已知别名。"""
    key = " ".join(clean_text(vehicle or "").split()).casefold()
    if not key:
        return ()
    keys = [key]
    if key[0] in _MARKERS:
        rest = key[1:].lstrip("\ufe0e\ufe0f ")
        key = key[0] + rest
        keys.extend((key, key[0] + " " + rest))
    if key in _ALIASES:
        keys.append(_ALIASES[key])
    return tuple(dict.fromkeys(keys))
