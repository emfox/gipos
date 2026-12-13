"""几何掩膜：中心箭头、外环与任务环都不参与匹配。规则见 docs/capture.md §6。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..core.errors import MapError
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


def mask_from_rgb(rgb: np.ndarray, base: np.ndarray | None = None, *, sat: float = 150.0, bright: float = 250.0) -> np.ndarray:
    """彩色版：只挖"真正的 UI"——高饱和图标（红 `!`、青色箭头）与近白文字/图标底。

    实测阈值：sat>55 会把红色屋顶也挖掉（蒙德城有效像素只剩 26%、conf 0.62）；
    放到 sat>150 / bright>=250 后保留屋顶、只去 UI，有效 53%、conf **0.766**。
    再加宽外环会掉到 0.53（外圈是暗角 + 一排 HUD 图标），所以环保持 0.20–0.85。
    """
    arr = np.asarray(rgb, dtype=np.int16)
    valid = np.asarray(base, dtype=bool) if base is not None else np.ones(arr.shape[:2], dtype=bool)
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    valid &= (mx - mn) < sat
    valid &= mx < bright
    return valid


def _dilate(mask: np.ndarray, px: int) -> np.ndarray:
    """方形膨胀（不依赖 scipy）：把 UI 图标连同描边一起吃掉。"""
    m = np.asarray(mask, dtype=bool)
    for _ in range(max(0, int(px))):
        m = (
            m
            | np.pad(m[1:, :], ((0, 1), (0, 0)))
            | np.pad(m[:-1, :], ((1, 0), (0, 0)))
            | np.pad(m[:, 1:], ((0, 0), (0, 1)))
            | np.pad(m[:, :-1], ((0, 0), (1, 0)))
        )
    return m


def ui_mask(rgb: np.ndarray, *, radius: float = 0.985, dilate_px: int = 3) -> np.ndarray:
    """小地图专用掩膜：整圆保留，只挖"真正的 UI"。

    与旧实现的区别（真机反馈）：
    - 中心只挖**蓝色三角形玩家箭头**（按颜色），不用大圆
    - 图标是"白框 + 黑实体"：按近黑 / 近白 / 高饱和检测后再膨胀，整块吃掉
    - 不再在 0.85R 处挖环（那会把环内的地图内容一起删掉）

    返回 bool：True = 有效（参与匹配）。
    """
    arr = np.asarray(rgb, dtype=np.int16)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise MapError("ui_mask needs an RGB frame")
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    rr = np.hypot(yy - cy, xx - cx) / (min(h, w) / 2.0)
    valid = rr <= radius

    r_ch, g_ch, b_ch = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    sat = mx - mn

    near_white = (mx >= 235) & (sat <= 25)          # 白框、文字、N 指北针
    near_black = mx <= 50                            # 图标黑实体、描边
    # 玩家箭头是"很亮的青色三角"：R≈46/G≈209/B≈226；青色建筑 R≈104/G≈162/B≈167，
    # 所以必须同时要求 G/B 都很亮，否则会把青色建筑一起挖掉（真机反馈）。
    cyan_arrow = (r_ch <= 90) & (g_ch >= 172) & (b_ch >= 172)
    red_marker = (r_ch >= 150) & (r_ch - g_ch >= 80) & (r_ch - b_ch >= 60)
    ui = near_white | near_black | cyan_arrow | red_marker
    return valid & ~_dilate(ui, dilate_px)
