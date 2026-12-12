"""测试公用夹具构造器（不依赖 fixture 二进制）。"""

from __future__ import annotations

import json
from pathlib import Path

from gipos.capture.synthetic import render
from gipos.core.png import write_png
from gipos.profile.store import Profile, Roi


def make_profile(side: int = 128, **over) -> Profile:
    base = dict(
        id=f"replay-{side}",
        roi=Roi(0, 0, side, side),
        client_size=(side, side),
        rotation_mode="fixed",
        diameter_px=side,
        epoch_at_creation="2026-11",
    )
    base.update(over)
    return Profile(**base)


def build_replay(dirpath: Path, frames: int = 3, side: int = 128, roi=None) -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    for i in range(frames):
        image = render(float(i * 40), 0.0, diameter_px=side, span_m=360.0, seed=i)
        write_png(dirpath / f"{i + 1:04d}.png", image)
    manifest = {
        "fps": 0.0,
        "roi": list(roi or [0, 0, side, side]),
        "profile": f"replay-{side}",
        "region": "teyvat",
        "resolution": [side, side],
        "expect": [{"frame": 1, "x": 0.0, "y": 0.0, "tol_m": 10}],
    }
    (dirpath / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
