"""几何掩膜：中心箭头、外环与任务环都不参与匹配。规则见 docs/capture.md §6。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..core.png import write_png


def geometric_mask(
    width: int,
    height: int,
    usable_ring: tuple[float, float] = (0.20, 0.85),
    quest_ring: tuple[float, float] = (0.62, 0.72),
    cave: bool = False,
) -> np.ndarray:
    """返回 HxW uint8（255 = 参与匹配，0 = 排除）。"""
    if width <= 0 or height <= 0:
        raise ValueError("mask size must be positive")
    lo, hi = usable_ring
    if cave:
        lo, hi = max(lo, 0.25), min(hi, 0.80)
    yy, xx = np.mgrid[0:height, 0:width]
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    radius = min(width, height) / 2.0
    r = np.hypot(xx - cx, yy - cy) / radius
    keep = (r >= lo) & (r <= hi)
    if quest_ring is not None:
        q0, q1 = quest_ring
        keep &= ~((r > q0) & (r < q1))
    return (keep * 255).astype(np.uint8)


def coverage(mask: np.ndarray) -> float:
    """参与匹配的像素占比（掩膜为 0 的比例）。"""
    total = mask.size
    if total == 0:
        return 1.0
    return float((mask == 0).sum()) / total


def save_mask(mask: np.ndarray, path: str | Path) -> None:
    write_png(path, np.repeat(mask[:, :, None], 3, axis=2))


def load_mask(path: str | Path) -> np.ndarray:
    from ..core.png import read_png

    rgb = read_png(path)
    gray = rgb[:, :, 0]
    return np.where(gray > 127, 255, 0).astype(np.uint8)
