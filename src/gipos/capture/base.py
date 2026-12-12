"""采集端口的公共结构：Frame、FrameSlot、RoiProvider 基类。

契约见 docs/interfaces.md §4；新增 provider 只需实现 `open/frames/describe/close`。
"""

from __future__ import annotations

import abc
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterator

import numpy as np

from ..profile.store import Profile


@dataclass(frozen=True)
class Frame:
    ts_mono: float
    ts_wall: float
    image: np.ndarray  # HxWx3 uint8 RGB
    meta: dict[str, Any]

    @property
    def size(self) -> tuple[int, int]:
        return (self.image.shape[1], self.image.shape[0])


class RoiProvider(abc.ABC):
    """只给像素，不解释内容（R5）。"""

    name = "base"

    @abc.abstractmethod
    def open(self, profile: Profile) -> None: ...

    @abc.abstractmethod
    def frames(self) -> Iterator[Frame]: ...

    @abc.abstractmethod
    def describe(self) -> dict[str, Any]: ...

    @abc.abstractmethod
    def close(self) -> None: ...

    # 便于 with 语句
    def __enter__(self) -> "RoiProvider":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FrameSlot:
    """深度 1 的帧槽：新帧覆盖旧帧，定位慢于采集时丢最旧（backpressure）。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._frame: Frame | None = None
        self._closed = False
        self.dropped = 0

    def put(self, frame: Frame) -> None:
        with self._cond:
            if self._frame is not None:
                self.dropped += 1
            self._frame = frame
            self._cond.notify()

    def get(self, timeout: float = 0.5) -> Frame | None:
        with self._cond:
            if self._frame is None and not self._closed:
                self._cond.wait(timeout)
            frame, self._frame = self._frame, None
            return frame

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._frame = None
            self._cond.notify_all()

    @property
    def closed(self) -> bool:
        return self._closed


def now() -> tuple[float, float]:
    return (time.monotonic(), time.time())
