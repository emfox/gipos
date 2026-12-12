"""手动位置源：给总线/适配器联调用，不依赖游戏也不依赖定位。

M2 的 `genshin-x11` 源接入后，这里仍然是排障时的"已知真值"。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

from ..core.position import Position


class ManualSource:
    name = "manual"

    def __init__(
        self,
        x: float = 0.0,
        y: float = 0.0,
        frame: str = "genshin-map",
        region: str = "teyvat",
        fps: float = 1.0,
    ) -> None:
        self.frame = frame
        self.region = region
        self.x = x
        self.y = y
        self.fps = max(0.1, float(fps))
        self.origin = os.urandom(4).hex()
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._publish: Callable[[Position], None] | None = None

    def start(self, publish: Callable[[Position], None]) -> None:
        self._publish = publish
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="source-manual", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        period = 1.0 / self.fps
        while not self._stop.is_set():
            self._seq += 1
            pos = Position(
                frame=self.frame,
                region=self.region,
                x=self.x,
                y=self.y,
                confidence=1.0,
                ts=time.time(),
                stale=False,
                source=self.name,
                origin=self.origin,
                seq=self._seq,
            )
            if self._publish is not None:
                self._publish(pos)
            self._stop.wait(period)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def health(self) -> dict[str, Any]:
        return {"state": "publishing", "fps": self.fps, "seq": self._seq}
