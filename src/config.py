"""配置加载与应用常量。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .i18n import tr


def _update_config_section(path: Path | str, section: str, values: dict[str, Any]) -> None:
    """只改 config.yaml 中某一段的指定字段；其他配置保留，写入失败时原文件不变。"""
    import os
    import tempfile
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or not isinstance(raw.get(section) or {}, dict):
        raise ValueError(tr("配置文件格式异常，请先检查 config.yaml"))
    if not isinstance(raw.get(section), dict):
        raw[section] = {}
    raw[section].update(values)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                         prefix=".config-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            yaml.safe_dump(raw, stream, allow_unicode=True, sort_keys=False)
        os.replace(temporary, p)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_game_nickname(path: Path | str, nickname: str) -> None:
    """只修改昵称字段；其他配置保留，写入失败时原文件不变。"""
    _update_config_section(path, "identity", {"my_nick": nickname})


def save_log_settings(path: Path | str, settings: "LogCfg") -> "LogCfg":
    """保存日志设置（供设置界面调用）。先按 LOG_LIMITS 校正，返回实际写入的值。

    写入成功后还需调用 diagnostics.apply_log_settings(返回值) 让本次运行立即生效。
    """
    checked = settings.clamped()
    _update_config_section(path, "logging", {
        "max_file_mb": checked.max_file_mb,
        "backups": checked.backups,
        "crash_max_mb": checked.crash_max_mb,
        "debug": checked.debug,
    })
    return checked


@dataclass
class PollCfg:
    state: int = 5          # 服务端串行, 官方前端整体 2Hz; 别再往上加
    map_img: int = 2        # 核对 map_generation 的节奏(底图按 gen 变化才下载)
    mission: int = 1
    mission_idle: float = 0.2
    indicators: float = 8   # /indicators: 姿态仪数据源(仅 ~1.1KB), 平滑交给插值, 不必更高


@dataclass
class SessionCfg:
    state_timeout: float = 5.0


@dataclass
class ReplayCfg:
    enabled: bool = False


@dataclass
class IdentityCfg:
    """我自己是谁 —— 8111 不提供阵营与"哪个是我", 载具识别靠这个昵称从击杀文案反推敌友。
    匹配忽略大小写/战队前缀/零宽分隔符, 所以填 示例玩家 也能命中 ^DEMO^ 示例玩家。"""
    my_nick: str = ""


@dataclass
class AttitudeCfg:
    """姿态仪与叠加层。invert_* 是真机标定结果：
    爬升(Vy +64.4)时 aviahorizon_pitch = -6.26；俯冲(Vy -205)时 +50.24 ⇒ 抬头为负, 必须翻正。
    若飞出来觉得方向不对, 改这里就行, 不用动代码。"""
    invert_pitch: bool = True
    invert_roll: bool = True
    size: int = 148
    smooth_tau: float = 0.08
    stale_after: float = 1.5
    show: tuple[str, ...] = ("attitude",)      # 默认只开姿态仪, 其余在「载具状态显示」里勾
    # 兼容旧配置字段。仪表仅在驾驶飞机时显示。
    auto_by_vehicle: bool = True


@dataclass
class AlertCfg:
    """状态栏提示阈值 + 威胁告警参数。

    低油、临界迎角和己方被击落只显示文字。
    只有威胁告警(附近队友连续阵亡 / 同一人连续击杀绕后)允许播 sound_file 指向的自定义
    音频(推荐 WAV), 留空 = 静音。发声通道集中在 src/ui/sfx.py(测试钉住)。"""
    enabled: bool = True
    low_fuel_kg: float = 1500.0
    stall_aoa_deg: float = 18.0
    aoa_hysteresis: float = 2.0
    # ---- 威胁告警(见 src/agent/threatwatch.py) ----
    sound_file: str = ""          # 自定义告警音频(WAV); 空 = 静音
    nearby_radius: float = 0.10   # "附近"队友判定半径(归一化; 0.10 ≈ 地图宽度 10%)
    nearby_count: int = 2         # 窗口内附近阵亡达到几个 → 告警
    nearby_window: float = 8.0    # 累计窗口(秒)
    rampage_gap: float = 20.0     # 连续击杀: 相邻两杀最大间隔(秒)
    rampage_count: int = 3        # 连续击杀: 从第几杀开始逐次告警


@dataclass
class CombatOverlayCfg:
    """独立置顶透明小窗(交战车型速览 + 告警横幅)。x/y < 0 = 自动贴屏幕右缘。"""
    enabled: bool = True
    x: int = -1
    y: int = -1
    ttl: float = 8.0              # 交战行存活秒数
    max_rows: int = 6             # 行数封顶, 防刷屏


@dataclass
class WebCfg:
    """手机和平板只读镜像。默认关闭，无鉴权，仅提供只读快照和事件流。
    要开只绑家庭局域网。host="0.0.0.0" 才能被手机访问到(注意防火墙放行)。"""
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 8321


# 日志设置的可选范围：(最小, 最大)。设置界面直接用它做输入限制。
LOG_LIMITS: dict[str, tuple[float, float]] = {
    "max_file_mb": (1, 50),     # 单个日志文件大小上限（MB）
    "backups": (1, 20),         # 每类日志保留的旧文件份数（至少 1，否则不会滚动）
    "crash_max_mb": (1, 10),    # crash.log 大小上限（MB）
}


@dataclass
class LogCfg:
    """日志存储上限。总占用上限 = 2 × max_file_mb × (backups + 1) + 2 × crash_max_mb。"""
    max_file_mb: float = 2
    backups: int = 5
    crash_max_mb: float = 1
    debug: bool = False         # 额外记录 DEBUG（排查问题时临时打开；环境变量 WT_DEBUG=1 同效）

    def clamped(self) -> "LogCfg":
        def clamp(key, value, cast):
            low, high = LOG_LIMITS[key]
            if not isinstance(value, (int, float)) or value != value:   # NaN 比较恒为假，会原样漏过
                value = getattr(LogCfg, key)
            return cast(min(max(value, low), high))
        return LogCfg(max_file_mb=clamp("max_file_mb", self.max_file_mb, float),
                      backups=clamp("backups", self.backups, int),
                      crash_max_mb=clamp("crash_max_mb", self.crash_max_mb, float),
                      debug=bool(self.debug))

    @property
    def total_limit_mb(self) -> float:
        return 2 * self.max_file_mb * (self.backups + 1) + 2 * self.crash_max_mb


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8111
    config_blk_path: str = ""
    poll: PollCfg = field(default_factory=PollCfg)
    session: SessionCfg = field(default_factory=SessionCfg)
    replay: ReplayCfg = field(default_factory=ReplayCfg)
    identity: IdentityCfg = field(default_factory=IdentityCfg)
    alerts: AlertCfg = field(default_factory=AlertCfg)
    attitude: AttitudeCfg = field(default_factory=AttitudeCfg)
    combat_overlay: CombatOverlayCfg = field(default_factory=CombatOverlayCfg)
    web: WebCfg = field(default_factory=WebCfg)
    data_dir: str = "data"
    logging: LogCfg = field(default_factory=LogCfg)
    # 读取 config.yaml 时发现的问题（解析失败、类型不对等），由启动自检写进日志。
    load_issues: list[str] = field(default_factory=list, repr=False, compare=False)


def _section(d: dict[str, Any], key: str, issues: list[str]) -> dict[str, Any]:
    value = d.get(key) or {}
    if not isinstance(value, dict):
        issues.append(f"{key} 应该是一组设置，实际是 {type(value).__name__}，已整段使用默认值")
        return {}
    return value


def _num(d: dict[str, Any], key: str, default, cast, issues: list[str] | None = None, where: str = ""):
    """容错取数: 缺失或类型不对都回默认, 不让一份手改坏的 yaml 把程序带崩。类型不对时记入 issues。"""
    if key not in d or d[key] is None:
        return cast(default)
    try:
        value = cast(d[key])
        # YAML 的 .inf / .nan 是合法浮点数：int() 会抛 OverflowError，float 则一路传到计算里
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("not finite")
        return value
    except (TypeError, ValueError, OverflowError):
        if issues is not None:
            issues.append(f"{where}{key} 的值 {d[key]!r} 无效，已使用默认值 {default}")
        return cast(default)


def _flag(d: dict[str, Any], key: str, default: bool, issues: list[str], where: str = "") -> bool:
    """开关值：接受 true/false、yes/no、on/off、1/0；其他写法记入 issues 并用默认值。"""
    value = d.get(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    issues.append(f"{where}{key} 的值 {value!r} 不是开关值，已使用默认值 {default}")
    return default


def _log_settings(d: dict[str, Any], issues: list[str]) -> LogCfg:
    dft = LogCfg()
    raw = LogCfg(max_file_mb=_num(d, "max_file_mb", dft.max_file_mb, float, issues, "logging."),
                 backups=_num(d, "backups", dft.backups, int, issues, "logging."),
                 crash_max_mb=_num(d, "crash_max_mb", dft.crash_max_mb, float, issues, "logging."),
                 debug=_flag(d, "debug", dft.debug, issues, "logging."))
    checked = raw.clamped()
    for key in LOG_LIMITS:
        if getattr(checked, key) != getattr(raw, key):
            low, high = LOG_LIMITS[key]
            issues.append(f"logging.{key} 的值 {getattr(raw, key)} 超出范围 {low}–{high}，"
                          f"已改用 {getattr(checked, key)}")
    return checked


def _names(d: dict[str, Any], key: str, default):
    raw = d.get(key, default)
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, (list, tuple)) and raw:
        return tuple(str(x).strip() for x in raw if str(x).strip())
    return tuple(default)


def load_config(path: Path | str) -> Config:
    raw: dict[str, Any] = {}
    issues: list[str] = []
    p = Path(path)
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8-sig") as f:
                raw = yaml.safe_load(f) or {}
        except Exception as error:
            issues.append(f"解析失败，全部使用默认值：{error}")
            raw = {}
    if not isinstance(raw, dict):
        issues.append(f"解析失败，文件内容不是一组设置（{type(raw).__name__}），全部使用默认值")
        raw = {}

    po = _section(raw, "poll", issues)
    se = _section(raw, "session", issues)
    rp = _section(raw, "replay", issues)
    idn = _section(raw, "identity", issues)
    al = _section(raw, "alerts", issues)
    at = _section(raw, "attitude", issues)
    co = _section(raw, "combat_overlay", issues)
    web = _section(raw, "web", issues)
    lg = _section(raw, "logging", issues)
    dft = Config()

    def num(d, key, default, cast, where=""):
        return _num(d, key, default, cast, issues, where)

    config = Config(
        host=str(raw.get("host", dft.host)),
        port=num(raw, "port", dft.port, int),
        config_blk_path=str(raw.get("config_blk_path", "") or ""),
        poll=PollCfg(
            state=num(po, "state", dft.poll.state, int, "poll."),
            map_img=num(po, "map_img", dft.poll.map_img, int, "poll."),
            mission=num(po, "mission", dft.poll.mission, int, "poll."),
            mission_idle=num(po, "mission_idle", dft.poll.mission_idle, float, "poll."),
            indicators=num(po, "indicators", dft.poll.indicators, float, "poll."),
        ),
        session=SessionCfg(state_timeout=num(se, "state_timeout", dft.session.state_timeout, float, "session.")),
        replay=ReplayCfg(enabled=bool(rp.get("enabled", dft.replay.enabled))),
        identity=IdentityCfg(my_nick=str(idn.get("my_nick", "") or "").strip()),
        alerts=AlertCfg(
            enabled=bool(al.get("enabled", dft.alerts.enabled)),
            low_fuel_kg=num(al, "low_fuel_kg", dft.alerts.low_fuel_kg, float, "alerts."),
            stall_aoa_deg=num(al, "stall_aoa_deg", dft.alerts.stall_aoa_deg, float, "alerts."),
            aoa_hysteresis=num(al, "aoa_hysteresis", dft.alerts.aoa_hysteresis, float, "alerts."),
            sound_file=str(al.get("sound_file", dft.alerts.sound_file) or ""),
            nearby_radius=num(al, "nearby_radius", dft.alerts.nearby_radius, float, "alerts."),
            nearby_count=num(al, "nearby_count", dft.alerts.nearby_count, int, "alerts."),
            nearby_window=num(al, "nearby_window", dft.alerts.nearby_window, float, "alerts."),
            rampage_gap=num(al, "rampage_gap", dft.alerts.rampage_gap, float, "alerts."),
            rampage_count=num(al, "rampage_count", dft.alerts.rampage_count, int, "alerts."),
        ),
        combat_overlay=CombatOverlayCfg(
            enabled=bool(co.get("enabled", dft.combat_overlay.enabled)),
            x=num(co, "x", dft.combat_overlay.x, int, "combat_overlay."),
            y=num(co, "y", dft.combat_overlay.y, int, "combat_overlay."),
            ttl=num(co, "ttl", dft.combat_overlay.ttl, float, "combat_overlay."),
            max_rows=num(co, "max_rows", dft.combat_overlay.max_rows, int, "combat_overlay."),
        ),
        attitude=AttitudeCfg(
            invert_pitch=bool(at.get("invert_pitch", dft.attitude.invert_pitch)),
            invert_roll=bool(at.get("invert_roll", dft.attitude.invert_roll)),
            size=num(at, "size", dft.attitude.size, int, "attitude."),
            smooth_tau=num(at, "smooth_tau", dft.attitude.smooth_tau, float, "attitude."),
            stale_after=num(at, "stale_after", dft.attitude.stale_after, float, "attitude."),
            show=_names(at, "show", dft.attitude.show),
        ),
        data_dir=str(raw.get("data_dir", dft.data_dir) or dft.data_dir),
        web=WebCfg(enabled=bool(web.get("enabled", dft.web.enabled)),
                   host=str(web.get("host", dft.web.host) or dft.web.host),
                   port=max(0, min(65535, num(web, "port", dft.web.port, int, "web.")))),
        logging=_log_settings(lg, issues),
        load_issues=issues,
    )
    if not 1 <= config.port <= 65535:
        issues.append(f"port 的值 {config.port} 超出范围，已使用默认值 {dft.port}")
        config.port = dft.port
    return config
