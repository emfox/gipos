"""进程内总线：单值语义 + 每个订阅者一个容量 1 的邮箱 + 单源仲裁。

语义见 docs/interfaces.md §2.1；HTTP 绑定必须与它行为一致（R4）。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from ..core.position import Position


@dataclass(frozen=True)
class Snapshot:
    position: Position | None
    age: float | None
    age_source: str  # mono | wall | skew | none

    def to_dict(self) -> dict[str, object]:
        if self.position is None:
            return {
                "schema": "gipos/position/1",
                "empty": True,
                "frame": None,
                "region": None,
                "x": None,
                "y": None,
                "confidence": None,
                "ts": None,
                "stale": None,
                "source": None,
                "origin": None,
                "seq": None,
                "age": None,
                "age_source": "none",
            }
        data = self.position.to_dict()
        data["empty"] = False
        data["age"] = None if self.age is None else round(self.age, 3)
        data["age_source"] = self.age_source
        return data


@dataclass(frozen=True)
class PublishResult:
    accepted: bool
    reason: str | None = None


class Subscription:
    """容量 2 的邮箱：尽量不丢 stale，但允许丢中间帧。"""

    _STOP = object()

    def __init__(
        self,
        bus: "InprocBus",
        callback: Callable[..., None],
        with_seq: bool = False,
    ) -> None:
        self._bus = bus
        self._callback = callback
        self._with_seq = with_seq
        # 盒子存 (event_seq, Position)：SSE 的 id 必须取"发布时"的序号，
        # 不能在回调里再读 latest（异步投递会让两条事件拿到同一个 id）
        self._box: deque[tuple[int, Position] | object] = deque(maxlen=2)
        self._cond = threading.Condition()
        self._closed = False
        self.id = f"sub-{id(self):x}"
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, name=f"bus-{self.id}", daemon=True)
        self._thread.start()

    def offer(self, pos: Position, seq: int) -> None:
        item = (seq, pos)
        with self._cond:
            if self._closed:
                return
            if len(self._box) == self._box.maxlen:
                # 盒子满了：新的 stale 优先保留；否则丢最旧的中间帧
                if not pos.stale:
                    self._box.popleft()
                    self.dropped += 1
                    self._box.append(item)
                else:
                    self._box[-1] = item
            else:
                self._box.append(item)
            self._cond.notify()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._box and not self._closed:
                    self._cond.wait(0.5)
                if self._closed and not self._box:
                    return
                item = self._box.popleft()
            if item is None:
                continue
            seq, pos = item  # type: ignore[misc]
            try:
                if self._with_seq:
                    self._callback(pos, seq)
                else:
                    self._callback(pos)
            except Exception:  # 订阅者异常不能影响总线
                pass

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._box.clear()
            self._cond.notify_all()
        self._thread.join(timeout=0.2)


class InprocBus:
    def __init__(self, source_lock: str = "genshin-x11", max_subscribers: int = 16) -> None:
        self.source_lock = source_lock
        self.max_subscribers = max_subscribers
        self._lock = threading.Lock()
        self._pos: Position | None = None
        self._mono_at: float | None = None
        self._subs: list[Subscription] = []
        self._closed = False
        self.publish_count = 0
        self.reject_count = 0
        self.event_seq = 0  # 总线级单调序号（SSE 的 id 用它，多源下仍唯一）

    # ---- 发布 ----

    def publish(self, pos: Position) -> PublishResult:
        with self._lock:
            if self._closed:
                return PublishResult(False, "closing")
            if self.source_lock and pos.source != self.source_lock:
                self.reject_count += 1
                return PublishResult(False, "source_locked")
            self._pos = pos
            self._mono_at = time.monotonic()
            self.publish_count += 1
            self.event_seq += 1
            subs = list(self._subs)
        seq = self.event_seq
        for sub in subs:
            sub.offer(pos, seq)
        return PublishResult(True)

    # ---- 读取 ----

    @property
    def last_event_seq(self) -> int:
        with self._lock:
            return self.event_seq

    def latest(self) -> Snapshot:
        with self._lock:
            pos = self._pos
            mono_at = self._mono_at
            if pos is None:
                return Snapshot(None, None, "none")
            if mono_at is not None:
                age = max(0.0, time.monotonic() - mono_at)
                return Snapshot(pos, age, "mono")
            age = max(0.0, time.time() - pos.ts)
            skew = abs(time.time() - pos.ts) > max(5.0, age * 2)
            return Snapshot(pos, age, "skew" if skew else "wall")

    # ---- 订阅 ----

    def subscribe(self, callback: Callable[..., None], with_seq: bool = False) -> Subscription:
        with self._lock:
            if self._closed:
                raise RuntimeError("bus is closed")
            if len(self._subs) >= self.max_subscribers:
                raise RuntimeError("too many subscribers")
            sub = Subscription(self, callback, with_seq=with_seq)
            self._subs.append(sub)
            return sub

    def close(self) -> None:
        with self._lock:
            self._closed = True
            subs = list(self._subs)
            self._subs.clear()
        for sub in subs:
            sub.close()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)
