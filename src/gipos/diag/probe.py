"""`gipos probe`：抓 N 帧、给诊断摘要，回答"没截到 / 没匹配上 / 没送达"。"""

from __future__ import annotations

import json
import time
from typing import Any

import numpy as np

from ..capture.base import Frame
from ..capture.dir import DirProvider
from ..capture.synthetic import SyntheticProvider, SyntheticStep
from ..capture.x11 import X11Provider
from ..core.config import Config
from ..core.errors import CaptureError
from ..core.events import EventLog
from ..profile.store import Profile


def make_provider(cfg: Config, kind: str):
    if kind == "dir":
        return DirProvider(cfg.dir.path, fps=0.0)
    if kind == "synthetic":
        return SyntheticProvider([SyntheticStep(0.0, 0.0)], fps=0.0)
    return X11Provider(
        window_hint_regex=cfg.x11.window_hint_regex,
        window_title_regex=cfg.x11.window_title_regex,
        window_id=cfg.x11.window_id,
        fps=cfg.x11.fps,
    )


def run_probe(
    cfg: Config,
    profile: Profile,
    frames: int = 10,
    kind: str = "x11",
    log: EventLog | None = None,
    as_json: bool = False,
) -> dict[str, Any]:
    provider = make_provider(cfg, kind)
    if log is not None:
        provider.log = log  # type: ignore[attr-defined]
    provider.open(profile)

    durations: list[float] = []
    sizes: set[tuple[int, int]] = set()
    stds: list[float] = []
    blank = 0
    last: Frame | None = None
    try:
        iterator = provider.frames()
        for _ in range(max(1, frames)):
            t0 = time.perf_counter()
            frame = next(iterator)
            waited_ms = (time.perf_counter() - t0) * 1000.0
            # frames() 会按 fps 节拍等待；真正的单帧耗时由 provider 自己记
            durations.append(float(frame.meta.get("capture_ms", waited_ms)))
            sizes.add(frame.size)
            std = float(frame.image.reshape(-1, 3).astype(np.float32).std())
            stds.append(std)
            if std < 1.0:
                blank += 1
            last = frame
    except StopIteration:
        pass
    finally:
        provider.close()

    p95 = float(np.percentile(durations, 95)) if durations else 0.0
    summary = {
        "provider": kind,
        "frames": len(durations),
        "fps": cfg.x11.fps if kind == "x11" else cfg.dir.fps,
        "size": list(sizes.pop()) if len(sizes) == 1 else [list(s) for s in sizes],
        "size_stable": len(sizes) <= 1,
        "p95_ms": round(p95, 2),
        "std_mean": round(float(np.mean(stds)), 2) if stds else 0.0,
        "blank_frames": blank,
        "window": (last.meta.get("window") if last else None),
        "roi": list(profile.roi.to_json().values()),
        "profile": {"id": profile.id, "rotation_mode": profile.rotation_mode,
                    "passed": bool(profile.self_check.get("passed"))},
        "capture": provider.describe(),
        "verdict": _verdict(durations, sizes, blank),
    }
    if log is not None:
        log.emit("probe.summary", frames=summary["frames"])
    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_probe(summary))
    return summary


def _verdict(durations: list[float], sizes: set[tuple[int, int]], blank: int) -> str:
    if not durations:
        return "no frames captured — check window/ROI (capture.*)"
    if len(sizes) > 1:
        return "frame size changed — profile mismatch (capture.mismatch)"
    if blank == len(durations):
        return "all frames blank — wrong window / compositor / exclusive fullscreen"
    return "capture OK"


def format_probe(summary: dict[str, Any]) -> str:
    lines = [
        f"window      : {summary['window']} client {summary['capture'].get('client_size')}",
        f"profile     : {summary['profile']['id']} (rotation {summary['profile']['rotation_mode']}, "
        f"passed {summary['profile']['passed']})",
        f"capture     : {summary['frames']} frames, {summary['fps']} fps, p95 {summary['p95_ms']} ms, "
        f"size {summary['size']}",
        f"stage.var   : mean {summary['std_mean']}",
        f"verdict     : {summary['verdict']}",
    ]
    return "\n".join(lines)
