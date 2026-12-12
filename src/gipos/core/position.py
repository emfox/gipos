"""Position：唯一的数据结构。规则见 docs/interfaces.md §1。"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

SCHEMA = "gipos/position/1"

_FRAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_REGION_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ORIGIN_RE = re.compile(r"^[0-9a-f]{8}$")

_KNOWN = {
    "schema", "frame", "region", "x", "y", "confidence",
    "ts", "stale", "source", "origin", "seq",
}


class InvalidPosition(ValueError):
    """线上格式不合法（HTTP 侧对应 400）。"""


@dataclass(frozen=True)
class Position:
    frame: str
    x: float
    y: float
    ts: float
    source: str
    origin: str
    seq: int
    region: str = "teyvat"
    confidence: float | None = None
    stale: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.validate()

    # ---- 校验 ----

    def validate(self) -> None:
        if not _FRAME_RE.match(self.frame):
            raise InvalidPosition(f"bad frame: {self.frame!r}")
        if not _REGION_RE.match(self.region):
            raise InvalidPosition(f"bad region: {self.region!r}")
        if not _SOURCE_RE.match(self.source):
            raise InvalidPosition(f"bad source: {self.source!r}")
        if not _ORIGIN_RE.match(self.origin):
            raise InvalidPosition(f"bad origin: {self.origin!r}")
        for name in ("x", "y"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise InvalidPosition(f"{name} must be a finite number")
            if abs(value) > 1e6:
                raise InvalidPosition(f"{name} out of range: {value}")
        if not isinstance(self.ts, (int, float)) or not math.isfinite(self.ts) or self.ts <= 0:
            raise InvalidPosition("ts must be a positive unix timestamp")
        if not isinstance(self.seq, int) or isinstance(self.seq, bool) or self.seq < 1:
            raise InvalidPosition("seq must be an integer >= 1")
        if not isinstance(self.stale, bool):
            raise InvalidPosition("stale must be a boolean")
        if self.confidence is not None:
            if not isinstance(self.confidence, (int, float)) or not math.isfinite(self.confidence):
                raise InvalidPosition("confidence must be a finite number")
            if not 0.0 <= self.confidence <= 1.0:
                raise InvalidPosition(f"confidence out of range: {self.confidence}")
        elif not self.stale:
            # stale=false 时必须给出置信度（不能让"省略"等价于满分可信）
            raise InvalidPosition("confidence is required when stale=false")

    # ---- 序列化 ----

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": SCHEMA,
            "frame": self.frame,
            "region": self.region,
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "ts": round(float(self.ts), 3),
            "stale": self.stale,
            "source": self.source,
            "origin": self.origin,
            "seq": self.seq,
        }
        if self.confidence is not None:
            out["confidence"] = round(float(self.confidence), 4)
        for key, value in self.extra.items():
            out.setdefault(key, value)
        return out

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.ts)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Position":
        if not isinstance(data, Mapping):
            raise InvalidPosition("body must be a JSON object")
        schema = data.get("schema", SCHEMA)
        if schema != SCHEMA:
            raise InvalidPosition(f"unsupported schema: {schema!r}")

        def need(key: str) -> Any:
            if key not in data or data[key] is None:
                raise InvalidPosition(f"missing field: {key}")
            return data[key]

        try:
            return cls(
                frame=need("frame"),
                region=data.get("region") or "teyvat",
                x=float(need("x")),
                y=float(need("y")),
                ts=float(need("ts")),
                stale=bool(data.get("stale", False)),
                source=need("source"),
                origin=need("origin"),
                seq=int(need("seq")),
                confidence=(None if data.get("confidence") is None else float(data["confidence"])),
                extra={k: v for k, v in data.items() if k not in _KNOWN},
            )
        except (TypeError, ValueError) as exc:
            raise InvalidPosition(str(exc)) from exc


class SeqGuard:
    """按 (source, origin) 丢弃乱序/重放；origin 变化即重置基线。

    见 docs/interfaces.md §1.2 规则 4：重启后 seq 重新计数不能被永久拒收。
    """

    def __init__(self) -> None:
        self._last: dict[tuple[str, str], int] = {}

    def accept(self, pos: Position) -> bool:
        key = (pos.source, pos.origin)
        last = self._last.get(key)
        if last is not None and pos.seq <= last:
            return False
        self._last[key] = pos.seq
        return True
