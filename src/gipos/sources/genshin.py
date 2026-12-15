"""实机位置源：采集 → 定位 → 节流发布（FR-3/5/8/10/21）。

状态机（docs/architecture.md §6.1）：waiting_window → capturing → checking → locating ⇄ degraded，
方向未锁定 → blocked_rotation（不发布任何新位置）。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

from ..core.config import LocateCfg
from ..core.errors import CaptureError, CaptureFatal, MapError
from ..core.events import EventLog
from ..core.position import Position
from ..locate.engine import Locator, LocateResult
from ..profile.mask import arrow_heading
from ..maps.regions import Region
from ..profile.store import Profile


class GenshinSource:
    name = "genshin-x11"

    def __init__(
        self,
        profile: Profile,
        region: Region,
        provider,
        cfg: LocateCfg,
        log: EventLog | None = None,
        mask=None,
        backend: str = "auto",
        frame: str = "genshin-map",
        map_provider=None,
        regions=None,
    ) -> None:
        self.profile = profile
        self.region = region
        self.provider = provider                       # 采集（RoiProvider）
        self.tiles = map_provider or provider          # 瓦片（MapProvider）
        self.cfg = cfg
        self.log = log
        self.frame = frame
        self.origin = os.urandom(4).hex()
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._publish: Callable[[Position], None] | None = None
        self._locator = Locator(region, self.tiles, profile, cfg, log=log, mask=mask, backend=backend,
                                regions=list(regions.values()) if isinstance(regions, dict) else regions)
        # 上次成功图层记忆：切换图层后写盘，下次启动直接用，省掉先试错图层的时间
        try:
            from pathlib import Path

            self._locator.region_memo_path = str(Path("var/geo/last_region.txt"))
            self._locator.span_memo_path = str(Path("var/geo/last_span.txt"))
            self._locator._load_span_memo()
        except Exception:
            pass
        self.state = "waiting_window"
        self.last_result: LocateResult | None = None
        self.last_publish: tuple[float, float, float, bool] | None = None  # x, y, ts_mono, stale
        self.last_error: str | None = None
        self._frames = 0

    # ---- 生命周期 ----

    def start(self, publish: Callable[[Position], None]) -> None:
        self._publish = publish
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="source-genshin", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        try:
            self.provider.close()
        except Exception:
            pass
        if self.tiles is not self.provider:
            try:
                self.tiles.close()
            except Exception:
                pass

    # ---- 主循环 ----

    def _run(self) -> None:
        # 先准备地图画布（可能要几十秒），再打开采集：
        # 反过来会先 open 一个 X display，闲置几十秒后第一次抓帧就阻塞（真机实测只出 1 帧）
        try:
            self._set_state("checking")
            canvas = self._locator.prepare()
            if canvas.tiles_ok == 0:
                raise MapError("coarse canvas has no tiles")
        except MapError as exc:
            self.last_error = exc.message
            self._set_state("degraded")
            return
        try:
            self.provider.open(self.profile)
            self._set_state("capturing")
        except CaptureError as exc:
            self.last_error = exc.message
            self._set_state("waiting_window")
            return
        self._set_state("locating")

        consecutive_failures = 0
        try:
            frames = self.provider.frames()
            while not self._stop.is_set():
                try:
                    frame = next(frames)
                except StopIteration:
                    break
                except CaptureFatal as exc:
                    self.last_error = exc.message
                    self._set_state("waiting_window")
                    break
                except CaptureError as exc:
                    self.last_error = exc.message
                    self._publish_stale()
                    self._set_state("degraded")
                    time.sleep(0.2)
                    # 生成器在异常后已耗尽，必须重建，否则下一轮直接 StopIteration 退出循环
                    frames = self.provider.frames()
                    continue

                self._frames += 1
                result = self._locator.locate(frame.image)
                self.last_result = result
                if self._log is not None:
                    self._log.debug if False else None
                try:
                    if self.log is not None:
                        self.log.emit("locate.frame", reason=result.reason,
                                      conf=round(result.confidence, 3),
                                      region=result.region)
                except Exception:
                    pass

                if result.reason == "hit":
                    consecutive_failures = 0
                    if self.state == "degraded":
                        self._set_state("locating")
                    heading = None
                    try:
                        heading = arrow_heading(frame.image)
                    except Exception:
                        heading = None
                    self._publish_position(result, ts=frame.ts_wall, heading=heading)
                else:
                    consecutive_failures += 1
                    if result.reason == "jump":
                        self._log("locate.suspect_jump", **{"from": _fmt(self.last_publish), "conf": result.confidence})
                    if consecutive_failures >= 3 and self.state != "degraded":
                        self._set_state("degraded")
                    self._publish_stale()
        finally:
            try:
                self.provider.close()
            except Exception:
                pass
            if self.state not in ("waiting_window", "blocked_rotation"):
                self._set_state("waiting_window")

    # ---- 发布 ----

    def _publish_position(self, result: LocateResult, ts: float, heading: float | None = None) -> None:
        """节流：位移 > publish_delta_m、距上次 > publish_interval_s、或从 stale 恢复时发布。"""
        assert result.x is not None and result.y is not None
        now = time.monotonic()
        x, y = result.x, result.y
        if self.last_publish is not None:
            lx, ly, lts, lstale = self.last_publish
            moved = ((x - lx) ** 2 + (y - ly) ** 2) ** 0.5
            due = moved > self.cfg.publish_delta_m or (now - lts) >= self.cfg.publish_interval_s or lstale
            if not due:
                return
        self.last_publish = (x, y, now, False)
        self._emit(x, y, result.confidence, ts, stale=False, heading=heading)

    def _publish_stale(self) -> None:
        if self.last_publish is None:
            return  # 没有历史值，不发（总线返回 empty）
        lx, ly, _lts, lstale = self.last_publish
        if lstale:
            return  # 只发一次
        self.last_publish = (lx, ly, time.monotonic(), True)
        self._emit(lx, ly, None, time.time(), stale=True)

    def _emit(self, x: float, y: float, conf: float | None, ts: float, stale: bool,
              heading: float | None = None) -> None:
        if self._publish is None:
            return
        self._seq += 1
        pos = Position(
            frame=self.frame,
            region=self._locator.region.id,
            x=x,
            y=y,
            confidence=conf,
            ts=ts,
            stale=stale,
            source=self.name,
            origin=self.origin,
            seq=self._seq,
            extra=({"heading": float(heading)} if heading is not None else {}),
        )
        self._publish(pos)

    # ---- 状态 ----

    def _set_state(self, new_state: str) -> bool:
        if new_state == self.state:
            return False
        old, self.state = self.state, new_state
        if self.log is not None:
            self.log.emit("source.state", **{"from": old, "to": new_state})
        return True

    def _log(self, event: str, **fields: Any) -> None:
        if self.log is not None:
            try:
                self.log.emit(event, **fields)
            except Exception:
                pass

    def health(self) -> dict[str, Any]:
        info = self._locator.health()
        info.update(
            {
                "state": self.state,
                "source": self.name,
                "frames_captured": self._frames,
                "last_error": self.last_error,
                "last": None if self.last_result is None else {
                    "reason": self.last_result.reason,
                    "conf": round(self.last_result.confidence, 3),
                    "span": self.last_result.span_m,
                    "timings": {k: round(v, 1) for k, v in self.last_result.timings.items()},
                },
            }
        )
        return info


def _fmt(last: tuple[float, float, float, bool] | None) -> str:
    if last is None:
        return "-"
    return f"{last[0]:.0f},{last[1]:.0f}"
