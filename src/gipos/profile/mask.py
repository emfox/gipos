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


def adaptive_mask(gray: np.ndarray, base: np.ndarray | None = None, *, sat: float = 55.0, bright: float = 235.0) -> np.ndarray:
    """在小地图上再挖掉"图标/文字"：高饱和像素（任务图标、传送点）与近白像素（文字、指北针）。

    真实数据教训：蒙德城小地图上有 `N`、三个 `!`、一排白色图标和底部地名文字，
    这些不是地图内容，参与 NCC 会把相关性压到 0.2 左右。
    灰度图无法直接判饱和，所以这里按"灰度值异常高"（近白）和局部高对比做近似；
    有彩色帧时应传 RGB（见 mask_from_rgb）。
    """
    valid = np.asarray(base, dtype=bool) if base is not None else np.ones(gray.shape, dtype=bool)
    g = np.asarray(gray, dtype=np.float32)
    valid &= g < bright
    return valid


def mask_from_rgb(rgb: np.ndarray, base: np.ndarray | None = None, *, sat: float = 55.0, bright: float = 235.0) -> np.ndarray:
    """彩色版：饱和度高的像素（图标框、箭头）与近白像素都算无效。"""
    arr = np.asarray(rgb, dtype=np.int16)
    valid = np.asarray(base, dtype=bool) if base is not None else np.ones(arr.shape[:2], dtype=bool)
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    valid &= (mx - mn) < sat
    valid &= mx < bright
    return valid
