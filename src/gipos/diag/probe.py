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
    locate: bool = False,
    tile_pack: str | None = None,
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
    if locate:
        summary["locate"] = _probe_locate(cfg, profile, kind, frames, log, tile_pack)
    if log is not None:
        log.emit("probe.summary", frames=summary["frames"])
    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_probe(summary))
    return summary


def _probe_locate(
    cfg: Config, profile: Profile, kind: str, frames: int, log, tile_pack: str | None = None
) -> dict[str, Any]:
    """在采集到的帧上跑一次定位，输出 conf / span / 各阶段耗时。"""
    import os
    from pathlib import Path

    from ..locate.engine import Locator
    from ..maps.regions import load_regions_json

    geo_dir = Path(os.path.expanduser(cfg.map.geo_dir))
    table = Path(cfg.map.region_table) if cfg.map.region_table else geo_dir / "regions.json"
    if not table.exists():
        return {"error": f"region table not found: {table}（先跑 calibrate --geo）"}
    table_data, regions = load_regions_json(table)
    region = next((r for r in regions if r.id == profile.region_default), None) or next(
        (r for r in regions if r.enabled), None
    )
    if region is None:
        return {"error": "no enabled region in table"}

    from ..profile.mask import geometric_mask, load_mask

    mask_path = Path(profile.dir or ".") / profile.mask_path
    mask = load_mask(mask_path) if mask_path.exists() else geometric_mask(profile.roi.w, profile.roi.h)
    provider = make_provider(cfg, kind)
    if tile_pack:
        from ..maps.offline import OfflineTileProvider

        map_provider = OfflineTileProvider(
            regions={r.id: r for r in regions}, root=tile_pack,
            level_offset=cfg.map.level_offset, log=log,
        )
    else:
        from ..maps.tiles import TileProvider

        map_provider = TileProvider(
            regions={r.id: r for r in regions},
            tile_url_template=cfg.map.tile_url_template,
            level_offset=cfg.map.level_offset,
            cache_dir=cfg.map.cache_dir,
            epoch=str(table_data.get("epoch") or "unknown"),
            cache_limit_mb=cfg.map.cache_limit_mb,
            cache_readonly=cfg.map.cache_readonly,
            log=log,
        )
    locator = Locator(region, map_provider, profile, cfg.locate, log=log, mask=mask,
                      backend=cfg.locate.match_backend)
    provider.open(profile)
    try:
        locator.prepare()
        rows = []
        iterator = provider.frames()
        for _ in range(max(1, frames)):
            try:
                frame = next(iterator)
            except StopIteration:
                break
            result = locator.locate(frame.image)
            rows.append(
                {
                    "reason": result.reason,
                    "conf": round(result.confidence, 3),
                    "span": result.span_m,
                    "x": None if result.x is None else round(result.x, 1),
                    "y": None if result.y is None else round(result.y, 1),
                    "total_ms": round(result.timings.get("total", 0.0), 1),
                    "coarse_ms": round(result.timings.get("coarse", 0.0), 1),
                    "fine_ms": round(result.timings.get("fine", 0.0), 1),
                }
            )
    finally:
        provider.close()
        try:
            map_provider.close()
        except Exception:
            pass
    hits = [row for row in rows if row["reason"] == "hit"]
    return {
        "region": region.id,
        "frames": len(rows),
        "hits": len(hits),
        "conf_p50": round(float(np.median([r["conf"] for r in rows])), 3) if rows else None,
        "rows": rows,
    }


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
