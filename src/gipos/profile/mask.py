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


def _components(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """4 邻域连通块：返回 [(area, y0, y1, x0, x1), ...]。用栈式 flood fill，不依赖 scipy。"""
    m = np.asarray(mask, dtype=bool)
    h, w = m.shape
    seen = np.zeros_like(m)
    out: list[tuple[int, int, int, int, int]] = []
    for sy in range(h):
        for sx in range(w):
            if not m[sy, sx] or seen[sy, sx]:
                continue
            stack = [(sy, sx)]
            seen[sy, sx] = True
            area = 0
            y0 = y1 = sy
            x0 = x1 = sx
            while stack:
                y, x = stack.pop()
                area += 1
                y0, y1 = min(y0, y), max(y1, y)
                x0, x1 = min(x0, x), max(x1, x)
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
            out.append((area, y0, y1, x0, x1))
    return out


def _fill_holes(block: np.ndarray) -> np.ndarray:
    """把一个连通块内部的"洞"填上，但**保持原有外形**（不做矩形化）。

    图标/传送点的内部细节（传送点中间的蓝、图标里的灰）是因为按颜色抓不到才漏的，
    它们四周被 UI 像素包围 → 用"从边框泛洪，没被泛到的非 UI 像素就是洞"来填。
    """
    b = np.asarray(block, dtype=bool)
    h, w = b.shape
    pad = np.pad(b, 1, constant_values=False)
    outside = np.zeros_like(pad)
    stack = [(0, 0)]
    outside[0, 0] = True
    while stack:
        y, x = stack.pop()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < pad.shape[0] and 0 <= nx < pad.shape[1] and not pad[ny, nx] and not outside[ny, nx]:
                outside[ny, nx] = True
                stack.append((ny, nx))
    holes = (~pad) & (~outside)
    return b | holes[1:-1, 1:-1]


def _clean_ui(ui: np.ndarray, *, min_speck: int = 25, icon_min: int = 35, icon_max: int = 90) -> np.ndarray:
    """清掉随机碎点，并把"图标类"连通块整块填成矩形。

    真机反馈：
    - 传送点中间是蓝色、图标内部有细节，按颜色挖不干净 → 对 compact 的块直接填 bbox
    - 顶部/底部会冒出 1–3 个随机像素被误判 → 面积 < min_speck 的块直接丢弃
    """
    ui = np.asarray(ui, dtype=bool)
    h, w = ui.shape
    cleaned = np.zeros_like(ui)
    for area, y0, y1, x0, x1 in _components(ui):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        # 随机碎点：又小又方（≤3×3 且面积 < 12）→ 丢弃（真机上顶部/底部会冒 1–3 个）
        if area < 12 and bh <= 3 and bw <= 3:
            continue
        # 保留原轮廓，只补内部空洞（不要把图标变成方块——用户明确反馈过）
        sub = ui[y0 : y1 + 1, x0 : x1 + 1]
        cleaned[y0 : y1 + 1, x0 : x1 + 1] |= _fill_holes(sub)
    return cleaned


def ui_mask(
    rgb: np.ndarray,
    *,
    radius: float = 0.82,
    dilate_px: int = 2,
    compass: tuple[float, float, float] = (0.475, 0.095, 0.070),
) -> np.ndarray:
    """小地图专用掩膜：整圆保留，只挖"真正的 UI"。

    与旧实现的区别（真机反馈）：
    - 中心只挖**蓝色三角形玩家箭头**（按颜色），不用大圆
    - 图标是"白框 + 黑实体"：按近黑 / 近白 / 高饱和检测后再膨胀，整块吃掉
    - 圆外 0.82R 以外是"渐隐圈"：小地图边缘半透明，露出的是 3D 场景（实测亮度 142→106→73→61），
      不是地图内容，必须排除。实测 radius=0.80 时 conf **0.871**，放整圆只有 0.56。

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
    # 指北针 "N" 是灰字（~200），既不是白也不黑：按位置挖一个小圆（小地图固定北向上）
    compass_disk = ((xx - compass[0] * w) ** 2 + (yy - compass[1] * h) ** 2) <= (compass[2] * min(h, w)) ** 2

    ui = near_white | near_black | cyan_arrow | red_marker | compass_disk
    ui = _clean_ui(ui)
    return valid & ~_dilate(ui, dilate_px)
