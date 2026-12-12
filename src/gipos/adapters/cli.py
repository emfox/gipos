"""CLI 适配器：轮询 /position 并打印一行。证明"新增显示端不必改位置源"（FR-12）。

只依赖线上格式（docs/interfaces.md §1/§2），不 import 位置源与采集。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, TextIO

from ..core.errors import BusError

KNOWN_FRAMES = {"genshin-map"}


@dataclass
class AdapterState:
    connected: bool = False
    following: bool = True
    last_seq: int | None = None
    last_error: str | None = None


class CliAdapter:
    frames = KNOWN_FRAMES
    regions: set[str] = set()

    def __init__(
        self,
        url: str = "http://127.0.0.1:8765",
        interval: float = 0.5,
        out: TextIO | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.interval = max(0.05, interval)
        self.out = out
        self.state = AdapterState()

    # ---- 契约方法 ----

    def attach(self, bus: Any = None) -> None:  # bus 可以是 URL 或对象
        if isinstance(bus, str):
            self.url = bus.rstrip("/")
        self.state.connected = False

    def on_position(self, payload: dict[str, Any]) -> str | None:
        """返回要打印的一行；不认识的 frame/region 返回 None（不显示）。"""
        frame = payload.get("frame")
        if frame not in KNOWN_FRAMES:
            return f"! unsupported frame: {frame}"
        if payload.get("empty"):
            return "… waiting for first position"
        x, y = payload.get("x"), payload.get("y")
        stale = bool(payload.get("stale"))
        conf = payload.get("confidence")
        age = payload.get("age")
        region = payload.get("region") or "teyvat"
        if self.regions and region not in self.regions:
            return f"… region {region} not supported by this adapter"
        flags = []
        if stale:
            flags.append("STALE")
        if age is not None and age > 5:
            flags.append(f"age={age:.1f}s")
        suffix = (" " + " ".join(flags)) if flags else ""
        conf_text = "?" if conf is None else f"{conf:.2f}"
        return f"[{region}] x={x:>9.2f} y={y:>9.2f} conf={conf_text}{suffix}"

    def detach(self) -> None:
        self.state.connected = False

    def poll_once(self) -> dict[str, Any] | None:
        try:
            with urllib.request.urlopen(f"{self.url}/position", timeout=1.0) as resp:
                if resp.status != 200:
                    self.state.last_error = f"HTTP {resp.status}"
                    return None
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            self.state.connected = False
            self.state.last_error = str(exc)
            return None
        self.state.connected = True
        self.state.last_error = None
        return payload

    def run(self, stop: threading.Event | None = None, once: bool = False, writer: Callable[[str], None] | None = None) -> int:
        write = writer or (lambda line: print(line, flush=True))
        stop = stop or threading.Event()
        while not stop.is_set():
            payload = self.poll_once()
            if payload is None:
                if once:
                    raise BusError(f"cannot reach bus at {self.url}: {self.state.last_error}")
                time.sleep(self.interval)
                continue
            seq = payload.get("seq")
            if seq != self.state.last_seq:
                line = self.on_position(payload)
                if line is not None:
                    write(line)
                self.state.last_seq = seq
            if once:
                return 0
            time.sleep(self.interval)
        return 0
