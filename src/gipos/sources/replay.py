"""回放位置源：把回放目录 manifest 里的 expect 逐条发布出去。

用途：在定位算法（M2）就位前，让总线/适配器能跑真·端到端回归（E2E）。
它不读像素，只读标注真值，因此绝不能用于实机导航。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..core.errors import ConfigError
from ..core.position import Position


class ReplaySource:
    name = "replay"

    def __init__(self, path: str | Path, fps: float = 2.0, loop: bool = False) -> None:
        self.path = Path(path)
        self.fps = max(0.1, float(fps))
        self.loop = loop
        self.region = "teyvat"
        self.frame = "genshin-map"
        self.origin = os.urandom(4).hex()
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._points: list[dict[str, Any]] = []
        self._publish: Callable[[Position], None] | None = None

    def load(self) -> list[dict[str, Any]]:
        manifest = self.path / "manifest.json"
        if not manifest.exists():
            raise ConfigError(f"replay dir has no manifest.json: {self.path}")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        expects = data.get("expect") or []
        points = [e for e in expects if "x" in e and "y" in e]
        if not points:
            raise ConfigError(f"{manifest}: no expect entries with x/y")
        self.region = data.get("region", "teyvat")
        self._points = points
        return points

    def start(self, publish: Callable[[Position], None]) -> None:
        self._publish = publish
        if not self._points:
            self.load()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="source-replay", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        period = 1.0 / self.fps
        while not self._stop.is_set():
            for point in self._points:
                if self._stop.is_set():
                    return
                self._seq += 1
                if self._publish is not None:
                    self._publish(
                        Position(
                            frame=self.frame,
                            region=point.get("region", self.region),
                            x=float(point["x"]),
                            y=float(point["y"]),
                            confidence=float(point.get("confidence", 0.99)),
                            ts=time.time(),
                            stale=bool(point.get("stale", False)),
                            source=self.name,
                            origin=self.origin,
                            seq=self._seq,
                        )
                    )
                self._stop.wait(period)
            if not self.loop:
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def health(self) -> dict[str, Any]:
        return {"state": "replaying", "points": len(self._points), "seq": self._seq}
