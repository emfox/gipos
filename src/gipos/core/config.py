"""配置加载与严格校验。

规则（docs/interfaces.md §7）：
- 未知键必须报错（FR-18），错误里要能看出文件与键名
- 越界值报错并给出区间
- 同一语义只允许一个键；同名键出现在两段即为配置错误
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .errors import ConfigError

DEFAULT_CONFIG_PATH = "~/.config/gipos/config.toml"


# ---------------------------------------------------------------- 校验原语


class _Spec:
    def __init__(
        self,
        default: Any,
        check: Callable[[Any], Any] | None = None,
        doc: str = "",
    ) -> None:
        self.default = default
        self.check = check
        self.doc = doc


def _int(lo: int | None = None, hi: int | None = None) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"expect integer, got {type(value).__name__}")
        if lo is not None and value < lo:
            raise ConfigError(f"must be >= {lo}, got {value}")
        if hi is not None and value > hi:
            raise ConfigError(f"must be <= {hi}, got {value}")
        return value

    return check


def _float(lo: float | None = None, hi: float | None = None) -> Callable[[Any], float]:
    def check(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"expect number, got {type(value).__name__}")
        value = float(value)
        if lo is not None and value < lo:
            raise ConfigError(f"must be >= {lo}, got {value}")
        if hi is not None and value > hi:
            raise ConfigError(f"must be <= {hi}, got {value}")
        return value

    return check


def _str(choices: tuple[str, ...] | None = None) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str):
            raise ConfigError(f"expect string, got {type(value).__name__}")
        if choices is not None and value not in choices:
            raise ConfigError(f"must be one of {choices}, got {value!r}")
        return value

    return check


def _bool() -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        if not isinstance(value, bool):
            raise ConfigError(f"expect boolean, got {type(value).__name__}")
        return value

    return check


def _regex() -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str):
            raise ConfigError("expect regex string")
        try:
            re.compile(value)
        except re.error as exc:
            raise ConfigError(f"invalid regex: {exc}") from exc
        return value

    return check


def _path(allow_empty: bool = False) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str):
            raise ConfigError("expect path string")
        if not value and not allow_empty:
            raise ConfigError("path must not be empty")
        return value

    return check


def _int_list(length: int | None = None, lo: int = 0, hi: int = 100_000) -> Callable[[Any], list[int]]:
    def check(value: Any) -> list[int]:
        if not isinstance(value, list) or not all(
            isinstance(v, int) and not isinstance(v, bool) for v in value
        ):
            raise ConfigError("expect list of integers")
        if length is not None and len(value) != length:
            raise ConfigError(f"expect exactly {length} integers, got {len(value)}")
        for v in value:
            if not lo <= v <= hi:
                raise ConfigError(f"value {v} out of range [{lo}, {hi}]")
        return list(value)

    return check


def _float_list(lo: float, hi: float) -> Callable[[Any], list[float]]:
    def check(value: Any) -> list[float]:
        if not isinstance(value, list) or not value:
            raise ConfigError("expect non-empty list of numbers")
        out: list[float] = []
        for v in value:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ConfigError("expect list of numbers")
            v = float(v)
            if not lo <= v <= hi:
                raise ConfigError(f"value {v} out of range [{lo}, {hi}]")
            out.append(v)
        return out

    return check


def _int_pair(lo: int, hi: int) -> Callable[[Any], list[int]]:
    def check(value: Any) -> list[int]:
        seq = _int_list(2, lo, hi)(value)
        if seq[0] >= seq[1]:
            raise ConfigError(f"expect [min, max] with min < max, got {seq}")
        return seq

    return check


# ---------------------------------------------------------------- 配置结构


@dataclass
class ProfileCfg:
    dir: str = "~/.config/gipos/profiles"
    active: str = "auto"


@dataclass
class LogCfg:
    level: str = "info"
    dir: str = "~/.local/state/gipos/log"
    format: str = "text"
    rotate_mb: int = 20
    keep: int = 5


@dataclass
class HttpCfg:
    bind: str = "127.0.0.1:8765"
    max_body_bytes: int = 4096
    sse_ping_s: int = 15
    max_subscribers: int = 16
    source_lock: str = "genshin-x11"


@dataclass
class X11Cfg:
    provider: str = "x11"
    window_hint_regex: str = "(?i)(yuan.?shen|genshin|steam_app_)"
    window_title_regex: str = "原神"
    window_id: int = 0
    roi: list[int] = field(default_factory=lambda: [59, 15, 218, 218])
    fps: float = 2.0


@dataclass
class WaylandCfg:
    provider: str = "wayland"
    restore_token: str = ""
    capture_full_output: bool = True


@dataclass
class DirCfg:
    provider: str = "dir"
    path: str = ""
    fps: float = 2.0
    loop: bool = False


@dataclass
class MapCfg:
    frame: str = "genshin-map"
    cache_dir: str = "~/.cache/gipos/tiles"
    cache_limit_mb: int = 1024
    cache_readonly: bool = False
    region_table: str = ""
    geo_dir: str = "~/.cache/gipos/geo"
    config_url: str = "https://assets.yuanshen.site/webapp.json"
    tile_url_template: str = "https://assets.yuanshen.site/tiles_{code}/{level}/{x}_{y}.{ext}"
    level_offset: int = 13
    zoom_range: list[int] = field(default_factory=lambda: [-3, 0])
    sniff_tile_format: bool = True


@dataclass
class SourceCfg:
    frame: str = "genshin-map"
    region_lock: str = ""


@dataclass
class ManualCfg:
    frame: str = "genshin-map"
    region: str = "teyvat"
    x: float = 0.0
    y: float = 0.0
    fps: float = 1.0


@dataclass
class LocateCfg:
    span_table_m: list[float] = field(default_factory=lambda: [360.0, 120.0])
    level_offset: int = 13                # 与 map.level_offset 同步（瓦片 level=z+offset；离线参考包用）
    regime_switch_margin: float = 0.05
    regime_switch_frames: int = 2
    z_sweep: int = -5
    z_coarse: int = -4
    z_mid: int = -2
    z_fine: int = -1
    z_fine_city: int = 0          # 城区档（小尺度）用更细的层：0.75 m/px
    z_coarse_city: int = -3       # 城区档粗搜用 z=-3（6 m/px）：z=-5 时 120 m 只有 5–10 px 模板
    city_span_max: float = 180.0  # span ≤ 该值视为城区档，精搜用 z_fine_city
    coarse_topk: int = 5
    coarse_verify_topk: int = 6
    track_window_px: int = 16
    mid_window_px: int = 24
    drift_check_s: float = 2.0
    drift_threshold_m: float = 50.0
    track_fail_to_relocate: int = 3
    confidence_min: float = 0.55
    track_confidence_min: float = 0.65
    cold_confidence_min: float = 0.80
    margin_min: float = 0.08
    agree_m: float = 5.0
    v_max_mps: float = 45.0
    jump_max_m: float = 45.0
    jump_confirm_frames: int = 2
    jump_confidence_min: float = 0.75
    region_candidates_max: int = 4
    other_regions_budget_s: float = 25.0   # 冷启动失败后试其它图层（分层/地下…）的时间预算
    region_switch_frames: int = 2
    region_strong_margin: float = 0.10
    region_weak_margin: float = 0.10
    region_canvas_lru: int = 3
    region_ambiguous_max_s: float = 30.0
    rotation_check: str = "off"   # 游戏小地图固定北向上（真机确认）；auto 仅用于换地图时排查
    rotation_check_s: float = 30.0
    rotation_angles_deg: int = 60
    rotation_margin: float = 0.05
    tex_min_std: float = 3.0
    tex_min_grad: float = 2.0
    match_min_std: float = 2.0
    use_ui_mask: bool = True
    cold_start: str = "sweep"        # tiles=离线参考分块冷启动；sweep=旧的 z_sweep 全图粗搜
    ref_dir: str = "var/tiles-ref"   # 预下载的 z=-1 参考瓦片根目录
    land_cache: str = "var/ref/land_z-4.npz"
    cold_tile_px: int = 3000
    cold_topk: int = 5
    cold_confidence_min_other: float = 0.70   # 非主图层（地下等）：渲染差异大，用更低门槛
    cold_margin_ratio: float = 1.8
    relocate_budget_s: float = 10.0    # 一次重定位的总时间预算（多图层串行时尤其重要）
    relocate_backoff_max_s: float = 5.0  # 连续重定位失败后的退避上限            # 峰/次峰 比值下限（比绝对分数更可靠的判据）     # 每帧用 UI 掩膜（箭头区域生长 + 图标模板）替代几何环掩膜   # NCC 低纹理门：窗口/模板在掩膜内的灰度标准差下限
    publish_delta_m: float = 2.5
    publish_interval_s: float = 1.0
    mask_adaptive: bool = False
    match_backend: str = "auto"  # auto | numpy | opencv


@dataclass
class Config:
    path: str
    profile: ProfileCfg
    log: LogCfg
    http: HttpCfg
    source: SourceCfg
    manual: ManualCfg
    x11: X11Cfg
    wayland: WaylandCfg
    dir: DirCfg
    map: MapCfg
    locate: LocateCfg
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("warnings", None)
        return data


# 段名 -> 键 -> 规格。段名用 TOML 的完整路径，键名用配置里的写法。
_SCHEMA: dict[str, dict[str, _Spec]] = {
    "profile": {
        "dir": _Spec("~/.config/gipos/profiles", _path()),
        "active": _Spec("auto", _str()),
    },
    "log": {
        "level": _Spec("info", _str(("debug", "info", "warn", "error"))),
        "dir": _Spec("~/.local/state/gipos/log", _path()),
        "format": _Spec("text", _str(("text", "json"))),
        "rotate_mb": _Spec(20, _int(1, 1000)),
        "keep": _Spec(5, _int(1, 50)),
    },
    "bus.http": {
        "bind": _Spec("127.0.0.1:8765", _str()),
        "max_body_bytes": _Spec(4096, _int(64, 1 << 20)),
        "sse_ping_s": _Spec(15, _int(1, 300)),
        "max_subscribers": _Spec(16, _int(1, 256)),
        "source_lock": _Spec("genshin-x11", _str()),
    },
    "source.genshin-x11": {
        "frame": _Spec("genshin-map", _str()),
        "region_lock": _Spec("", _str()),
    },
    "source.manual": {
        "frame": _Spec("genshin-map", _str()),
        "region": _Spec("teyvat", _str()),
        "x": _Spec(0.0, _float(-1e6, 1e6)),
        "y": _Spec(0.0, _float(-1e6, 1e6)),
        "fps": _Spec(1.0, _float(0.1, 10.0)),
    },
    "capture.x11": {
        "provider": _Spec("x11", _str(("x11",))),
        "window_hint_regex": _Spec("(?i)(yuan.?shen|genshin|steam_app_)", _regex()),
        "window_title_regex": _Spec("原神", _regex()),
        "window_id": _Spec(0, _int(0)),
        "roi": _Spec([59, 15, 218, 218], _int_list(4)),
        "fps": _Spec(2.0, _float(0.2, 10.0)),
    },
    "capture.wayland": {
        "provider": _Spec("wayland", _str(("wayland",))),
        "restore_token": _Spec("", _str()),
        "capture_full_output": _Spec(True, _bool()),
    },
    "capture.dir": {
        "provider": _Spec("dir", _str(("dir",))),
        "path": _Spec("", _path(allow_empty=True)),
        "fps": _Spec(2.0, _float(0.0, 60.0)),
        "loop": _Spec(False, _bool()),
    },
    "map.yuanshen-tiles": {
        "frame": _Spec("genshin-map", _str()),
        "cache_dir": _Spec("~/.cache/gipos/tiles", _path()),
        "cache_limit_mb": _Spec(1024, _int(64, 100_000)),
        "cache_readonly": _Spec(False, _bool()),
        "region_table": _Spec("", _path(allow_empty=True)),
        "geo_dir": _Spec("~/.cache/gipos/geo", _path()),
        "config_url": _Spec("https://assets.yuanshen.site/webapp.json", _str()),
        "tile_url_template": _Spec(
            "https://assets.yuanshen.site/tiles_{code}/{level}/{x}_{y}.{ext}", _str()
        ),
        "level_offset": _Spec(13, _int(-64, 64)),
        "zoom_range": _Spec([-3, 0], _int_pair(-64, 64)),
        "sniff_tile_format": _Spec(True, _bool()),
    },
    "locate": {
        "span_table_m": _Spec([360.0, 120.0], _float_list(10.0, 5000.0)),
        "regime_switch_margin": _Spec(0.05, _float(0.0, 1.0)),
        "regime_switch_frames": _Spec(2, _int(1, 20)),
        "z_sweep": _Spec(-5, _int(-64, 64)),
        "z_coarse": _Spec(-4, _int(-64, 64)),
        "z_mid": _Spec(-2, _int(-64, 64)),
        "z_fine": _Spec(-1, _int(-64, 64)),
        "coarse_topk": _Spec(5, _int(1, 32)),
        "coarse_verify_topk": _Spec(6, _int(1, 16)),
        "track_window_px": _Spec(16, _int(1, 512)),
        "mid_window_px": _Spec(24, _int(1, 512)),
        "drift_check_s": _Spec(2.0, _float(0.2, 60.0)),
        "drift_threshold_m": _Spec(50.0, _float(1.0, 1000.0)),
        "track_fail_to_relocate": _Spec(3, _int(1, 20)),
        "confidence_min": _Spec(0.55, _float(0.0, 1.0)),
        "track_confidence_min": _Spec(0.65, _float(0.0, 1.0)),
        "cold_confidence_min": _Spec(0.80, _float(0.0, 1.0)),
        "margin_min": _Spec(0.08, _float(0.0, 1.0)),
        "agree_m": _Spec(5.0, _float(0.0, 1000.0)),
        "v_max_mps": _Spec(45.0, _float(0.0, 200.0)),
        "jump_max_m": _Spec(45.0, _float(0.0, 1000.0)),
        "jump_confirm_frames": _Spec(2, _int(1, 20)),
        "jump_confidence_min": _Spec(0.75, _float(0.0, 1.0)),
        "region_candidates_max": _Spec(4, _int(1, 16)),
        "other_regions_budget_s": _Spec(25.0, _float(0.0, 600.0)),
        "region_switch_frames": _Spec(2, _int(1, 20)),
        "region_strong_margin": _Spec(0.10, _float(0.0, 1.0)),
        "region_weak_margin": _Spec(0.10, _float(0.0, 1.0)),
        "region_canvas_lru": _Spec(3, _int(1, 16)),
        "region_ambiguous_max_s": _Spec(30.0, _float(0.0, 600.0)),
        "rotation_check": _Spec("off", _str(("off", "auto", "assume_fixed"))),
        "rotation_check_s": _Spec(30.0, _float(1.0, 3600.0)),
        "rotation_angles_deg": _Spec(60, _int(0, 180)),
        "rotation_margin": _Spec(0.05, _float(0.0, 1.0)),
        "tex_min_std": _Spec(3.0, _float(0.0, 255.0)),
        "tex_min_grad": _Spec(2.0, _float(0.0, 255.0)),
        "publish_delta_m": _Spec(2.5, _float(0.0, 1000.0)),
        "publish_interval_s": _Spec(1.0, _float(0.1, 60.0)),
        "mask_adaptive": _Spec(False, _bool()),
        "match_backend": _Spec("auto", _str(("auto", "numpy", "opencv"))),
        "level_offset": _Spec(13, _int(-64, 64)),
        "use_ui_mask": _Spec(True, _bool()),
        "match_min_std": _Spec(2.0, _float(0.0, 255.0)),
        "z_fine_city": _Spec(0, _int(-6, 4)),
        "city_span_max": _Spec(180.0, _float(1.0, 5000.0)),
        "z_coarse_city": _Spec(-3, _int(-6, 4)),
        "cold_start": _Spec("sweep", _str(("sweep", "tiles"))),
        "ref_dir": _Spec("var/tiles-ref", _str(None)),
        "land_cache": _Spec("var/ref/land_z-4.npz", _str(None)),
        "cold_tile_px": _Spec(3000, _int(256, 6000)),
        "cold_topk": _Spec(5, _int(1, 20)),
        "cold_confidence_min_other": _Spec(0.70, _float(0.0, 1.0)),
        "cold_margin_ratio": _Spec(1.8, _float(1.0, 20.0)),
        "relocate_budget_s": _Spec(10.0, _float(1.0, 120.0)),
        "relocate_backoff_max_s": _Spec(5.0, _float(0.5, 60.0)),
    },
}

_ENV_OVERRIDES: dict[str, str] = {
    "GIPOS_LOG_LEVEL": "log.level",
    "GIPOS_LOG_FORMAT": "log.format",
    "GIPOS_BUS_BIND": "bus.http.bind",
    "GIPOS_PROFILE_ACTIVE": "profile.active",
}


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """读取并校验配置。文件不存在时使用默认值（附一条警告）。"""
    cfg_path = Path(os.path.expanduser(path or DEFAULT_CONFIG_PATH))
    raw: dict[str, Any] = {}
    warnings: list[str] = []
    if cfg_path.exists():
        try:
            with cfg_path.open("rb") as fh:
                raw = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{cfg_path}: {exc}") from exc
        except OSError as exc:
            raise ConfigError(f"{cfg_path}: {exc}") from exc
    else:
        warnings.append(f"config not found, using defaults: {cfg_path}")

    sections = _flatten(raw, cfg_path)
    values: dict[str, dict[str, Any]] = {}
    for section, spec in _SCHEMA.items():
        provided = sections.get(section, {})
        unknown = set(provided) - set(spec)
        if unknown:
            keys = ", ".join(sorted(unknown))
            raise ConfigError(f"{cfg_path}: unknown key(s) in [{section}]: {keys}")
        values[section] = {}
        for key, key_spec in spec.items():
            if key not in provided:
                values[section][key] = key_spec.default
                continue
            try:
                values[section][key] = key_spec.check(provided[key])  # type: ignore[misc]
            except ConfigError as exc:
                raise ConfigError(f"{cfg_path}: [{section}].{key}: {exc}") from exc

    # 环境变量覆盖
    for env_name, dotted in _ENV_OVERRIDES.items():
        if env_name in os.environ:
            section, key = dotted.split(".", 1)
            if key not in _SCHEMA[section]:
                continue
            try:
                values[section][key] = _SCHEMA[section][key].check(os.environ[env_name])
            except ConfigError as exc:
                raise ConfigError(f"env {env_name}: {exc}") from exc

    bind = values["bus.http"]["bind"]
    if not _valid_bind(bind):
        raise ConfigError(f"[bus.http].bind must be host:port, got {bind!r}")

    return Config(
        path=str(cfg_path),
        profile=ProfileCfg(**values["profile"]),
        log=LogCfg(**values["log"]),
        http=HttpCfg(**values["bus.http"]),
        source=SourceCfg(**values["source.genshin-x11"]),
        manual=ManualCfg(**values["source.manual"]),
        x11=X11Cfg(**values["capture.x11"]),
        wayland=WaylandCfg(**values["capture.wayland"]),
        dir=DirCfg(**values["capture.dir"]),
        map=MapCfg(**values["map.yuanshen-tiles"]),
        locate=LocateCfg(**values["locate"]),
        warnings=warnings,
    )


def _valid_bind(bind: str) -> bool:
    if bind.count(":") != 1:
        return False
    host, _, port = bind.partition(":")
    if not host:
        return False
    return port.isdigit() and 0 < int(port) < 65536


def _flatten(raw: dict[str, Any], path: Path) -> dict[str, dict[str, Any]]:
    """把 TOML 的嵌套 dict 压成 "a.b" -> {key: value}，并拒绝非表值。"""
    out: dict[str, dict[str, Any]] = {}

    def walk(prefix: str, node: dict[str, Any]) -> None:
        for key, value in node.items():
            dotted = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                out.setdefault(dotted, {})
                walk(dotted, value)
            else:
                # 顶层散键（如 frame = ...）→ 属于 prefix 段
                if not prefix:
                    raise ConfigError(
                        f"{path}: key {key!r} must live in a section, e.g. [{key}]"
                    )
                out.setdefault(prefix, {})[key] = value

    walk("", raw)
    return out
