"""目录回放：按 manifest.json 顺序产出 PNG 帧，用于离线测试与回归。

目录结构见 docs/capture.md §4.3。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterator

from ..core.errors import CaptureError, CaptureFatal
from ..core.png import PNGError, read_png
from ..profile.store import Profile
from .base import Frame, RoiProvider, now


class DirProvider(RoiProvider):
    name = "dir"

    def __init__(self, path: str | Path, fps: float | None = None, loop: bool = False) -> None:
        self.root = Path(path)
        self.fps_override = fps
        self.loop = loop
        self.fps = 2.0
        self.manifest: dict[str, Any] = {}
        self._files: list[Path] = []
        self._profile: Profile | None = None
        self._index = 0
        self._closed = False

    def open(self, profile: Profile) -> None:
        self._profile = profile
        if not self.root.is_dir():
            raise CaptureFatal(f"replay directory not found: {self.root}")
        manifest_path = self.root / "manifest.json"
        if manifest_path.exists():
            try:
                self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise CaptureFatal(f"bad manifest {manifest_path}: {exc}") from exc
        self.fps = float(
            self.fps_override
            if self.fps_override is not None
            else self.manifest.get("fps", 2.0)
        )
        self._files = sorted(p for p in self.root.iterdir() if p.suffix.lower() == ".png")
        if not self._files:
            raise CaptureFatal(f"no PNG frames in {self.root}")

        declared = self.manifest.get("roi")
        if declared and tuple(declared[2:4]) != (profile.roi.w, profile.roi.h):
            raise CaptureError(
                "manifest roi size does not match profile",
                expect=(profile.roi.w, profile.roi.h),
                actual=tuple(declared[2:4]),
            )

    def frames(self) -> Iterator[Frame]:
        if self._profile is None:
            raise CaptureFatal("open() must be called first")
        period = 1.0 / self.fps if self.fps > 0 else 0.0
        next_at = now()[0]
        while not self._closed:
            for path in self._files:
                if self._closed:
                    return
                frame_started = now()[0]
                try:
                    image = read_png(path)
                except PNGError as exc:
                    self._report("capture.bad_frame", path=str(path))
                    _ = exc
                    continue
                if (image.shape[1], image.shape[0]) != (self._profile.roi.w, self._profile.roi.h):
                    raise CaptureError(
                        "frame size does not match profile",
                        expect=(self._profile.roi.w, self._profile.roi.h),
                        actual=(image.shape[1], image.shape[0]),
                    )
                ts_mono, ts_wall = now()
                capture_ms = (ts_mono - frame_started) * 1000.0
                self._index += 1
                yield Frame(
                    ts_mono=ts_mono,
                    ts_wall=ts_wall,
                    image=image,
                    meta={
                        "provider": self.name,
                        "client_size": self.manifest.get("resolution") or (0, 0),
                        "roi": (self._profile.roi.x, self._profile.roi.y, self._profile.roi.w, self._profile.roi.h),
                        "window": None,
                        "index": self._index,
                        "scale_hint": self.manifest.get("ui_scale"),
                        "source_path": path.name,
                        "capture_ms": round(capture_ms, 3),
                    },
                )
                if period > 0:
                    next_at += period
                    sleep_for = next_at - now()[0]
                    if sleep_for > 0:
                        time.sleep(sleep_for)
                else:
                    next_at = now()[0]
            if not self.loop:
                return

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "dir": str(self.root),
            "frames": len(self._files),
            "fps": self.fps,
            "loop": self.loop,
            "manifest": {
                k: self.manifest.get(k)
                for k in ("region", "resolution", "ui_scale", "game_version")
                if k in self.manifest
            },
        }

    def close(self) -> None:
        self._closed = True

    def _report(self, event: str, **fields: Any) -> None:
        log = getattr(self, "log", None)
        if log is not None:
            log.emit(event, **fields)
