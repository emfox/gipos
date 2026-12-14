"""事件词汇表与日志。

事件名是契约（docs/interfaces.md §8）：未登记的名字直接报错，
避免实现里各自造名导致日志无法聚合（FR-17）。
"""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any, TextIO

LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}

# name -> (level, 关键字段提示)
EVENTS: dict[str, tuple[str, str]] = {
    "capture.timeout": ("warn", "elapsed_ms, streak"),
    "capture.no_window": ("warn", "candidates"),
    "capture.mismatch": ("error", "expect, actual"),
    "capture.roi_oob": ("error", "roi, client_size"),
    "capture.blank": ("warn", "roi"),
    "capture.suspended": ("info", "reason"),
    "capture.recover": ("info", "after_s"),
    "capture.portal_denied": ("error", ""),
    "capture.bad_frame": ("warn", "path"),
    "map.tile_missing": ("debug", "z, x, y"),
    "map.tile_blank": ("debug", "z, count"),
    "map.cache_readonly": ("warn", "dir"),
    "map.warming": ("info", "missing, total"),
    "map.ready": ("info", "cached"),
    "map.unavailable": ("error", "epoch"),
    "map.projection_mismatch": ("error", "residual_px"),
    "map.epoch_changed": ("warn", "from, to"),
    "map.region_probe": ("info", "region, enabled, zoom_range"),
    "locate.hit": ("debug", "conf, margin, dt_ms"),
    "locate.hold": ("debug", "reason, conf"),
    "locate.cold_failed": ("error", "error"),
    "locate.frame": ("debug", "reason, conf, region"),
    "locate.no_texture": ("debug", "std, coverage"),
    "locate.suspect_jump": ("warn", "from, to, conf"),
    "locate.jump_accepted": ("info", "from, to, conf"),
    "locate.retry_lower_zoom": ("info", "from_z, to_z"),
    "locate.relocate": ("info", "reason, ms"),
    "locate.budget_exceeded": ("warn", "stage, ms"),
    "locate.rotation_detected": ("error", "best_deg, score0, score_best"),
    "locate.rotation_assumed": ("warn", "since_s"),
    "locate.regime_switch": ("info", "from, to, score"),
    "locate.regime_unknown": ("warn", "scores"),
    "locate.region_ambiguous": ("warn", "scores"),
    "locate.assumption_broken": ("error", "conf_p95"),
    "source.state": ("info", "from, to"),
    "source.region_switch": ("info", "from, to, ncc, reason"),
    "source.frame_dropped": ("warn", "count"),
    "bus.publish": ("debug", "seq, delta_m, stale"),
    "bus.public_bind": ("warn", "addr"),
    "bus.slow_subscriber": ("warn", "id, dropped"),
    "bus.source_rejected": ("warn", "source, active"),
    "config.stale": ("warn", "mtime"),
    "adapter.unknown_frame": ("error", "frame"),
    "adapter.unknown_region": ("info", "region"),
    "adapter.degenerate_projection": ("error", "residual_px"),
    "profile.loaded": ("info", "id, roi"),
    "profile.rejected": ("error", "reason"),
    "probe.summary": ("info", "frames"),
    "calibrate.saved": ("info", "id"),
}


class EventLog:
    """一行一条、可切 json 的最小日志器。"""

    def __init__(
        self,
        level: str = "info",
        fmt: str = "text",
        stream: TextIO | None = None,
    ) -> None:
        if level not in LEVELS:
            raise ValueError(f"unknown log level: {level}")
        if fmt not in ("text", "json"):
            raise ValueError(f"unknown log format: {fmt}")
        self.level = LEVELS[level]
        self.fmt = fmt
        self.stream = stream if stream is not None else sys.stderr
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []  # 测试用

    def emit(self, event: str, **fields: Any) -> None:
        if event not in EVENTS:
            raise KeyError(f"unregistered event: {event}")
        level, _hint = EVENTS[event]
        if LEVELS[level] < self.level:
            return
        rec = {
            "ts": time.time(),
            "level": level,
            "event": event,
            **{k: v for k, v in fields.items() if v is not None},
        }
        with self._lock:
            self.records.append(rec)
            if self.fmt == "json":
                self.stream.write(json.dumps(rec, ensure_ascii=False) + "\n")
            else:
                stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(rec["ts"]))
                rest = " ".join(f"{k}={_fmt(v)}" for k, v in rec.items() if k not in ("ts", "level", "event"))
                self.stream.write(f"{stamp} {level.upper():5s} {event} {rest}".rstrip() + "\n")
            self.stream.flush()


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def names_for_module(prefix: str) -> list[str]:
    return sorted(n for n in EVENTS if n.startswith(prefix + "."))
