"""只从本地已保存回放的文件头核对对局模式。"""
from datetime import datetime
import struct


def replay_modes(folder):
    """只读本地 WRPL 头。模式位沿用已核验的陆历回放规则，未知标志不推断。"""
    matches = []
    if not folder:
        return matches
    for path in sorted(folder.glob("*.wrpl"), reverse=True)[:150]:
        try:
            with path.open("rb") as f:
                head = f.read(1234)
            end = path.stat().st_mtime
        except OSError:
            continue
        if len(head) != 1234 or head[:4] != b"\xe5\xac\x00\x10":
            continue
        start = struct.unpack_from("<I", head, 908)[0]
        mission = head[136:396].split(b"\0", 1)[0].lower()
        if not 0 < end - start < 7200:
            continue
        if b"/cta/planes/historical/" in mission:
            mode = "air_rb"
        elif b"/cta/planes/arcade/" in mission:
            mode = "air_ab"
        elif b"/cta/tanks/" in mission and head[688] & 15 in (0, 5):
            mode = "ground_rb" if head[688] & 15 == 5 else "ground_ab"
        else:
            continue
        matches.append((start, end, mode))
    return matches


def matched_mode(matches, stamp, estimate, *, allow_buffer=False):
    when = datetime.fromisoformat(stamp).timestamp()
    modes = [m for start, end, m in matches if start <= when <= end + 5]
    if allow_buffer and not modes:
        # 旧 HUD 日志首次接入时可能一次收到刚结束的一局。
        modes = [m for start, end, m in matches if 5 < when - end <= 90]
    if len(modes) == 1 and modes[0].split("_")[0] == estimate.split("_")[0]:
        return modes[0]
    return ""
