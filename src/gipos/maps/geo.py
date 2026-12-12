"""坐标换算：站点画布像素 ↔ frame（米）。公式见 docs/geo.md §3.2。

唯一权威关系：
    canvas_x(z) = (lat + center[0]) * 2^z
    canvas_y(z) = (lng + center[1]) * 2^z
    x = k0 * lat,  y = -k0 * lng
因此：
    x = k0 * (X / 2^z - center[0])
    y = -k0 * (Y / 2^z - center[1])
"""

from __future__ import annotations

from dataclasses import dataclass

from ..core.frames import FRAMES, get_frame


@dataclass(frozen=True)
class Canvas:
    """某个 region 在某个 zoom 下的画布几何（像素）。"""

    center: tuple[float, float]
    size: tuple[float, float]
    tiles_offset: tuple[float, float]


def k0_for(frame: str = "genshin-map") -> float:
    return get_frame(frame).k0_m_per_px


def meters_per_px(z: int, frame: str = "genshin-map") -> float:
    """站点 zoom z 下 1 画布像素多少米。z 可为负。"""
    return k0_for(frame) / float(2 ** z)


def canvas_from_latlng(lat: float, lng: float, canvas: Canvas, z: int) -> tuple[float, float]:
    scale = float(2 ** z)
    return ((lat + canvas.center[0]) * scale, (lng + canvas.center[1]) * scale)


def latlng_from_canvas(x_px: float, y_px: float, canvas: Canvas, z: int) -> tuple[float, float]:
    scale = float(2 ** z)
    return (x_px / scale - canvas.center[0], y_px / scale - canvas.center[1])


def px_to_frame(
    x_px: float, y_px: float, canvas: Canvas, z: int, frame: str = "genshin-map"
) -> tuple[float, float]:
    k0 = k0_for(frame)
    scale = float(2 ** z)
    return (k0 * (x_px / scale - canvas.center[0]), -k0 * (y_px / scale - canvas.center[1]))


def frame_to_px(
    x: float, y: float, canvas: Canvas, z: int, frame: str = "genshin-map"
) -> tuple[float, float]:
    k0 = k0_for(frame)
    scale = float(2 ** z)
    return ((x / k0 + canvas.center[0]) * scale, (-y / k0 + canvas.center[1]) * scale)


def canvas_bbox_frame(canvas: Canvas, frame: str = "genshin-map") -> tuple[tuple[float, float], tuple[float, float]]:
    """画布 [0, size] 的 frame 包围盒（派生值，不手写）。

    实测（G5）：站点画布原点在 latlng=(0,0)，`tilesOffset` 不参与画布↔瓦片换算，
    因此这里也用 0..size，而不是 tilesOffset..tilesOffset+size。
    """
    x0, y0 = 0.0, 0.0
    x1, y1 = canvas.size[0], canvas.size[1]
    # 画布像素 → frame：x = k0 * (px - center)
    fx0, fy0 = px_to_frame(x0, y1, canvas, 0, frame)  # 左下
    fx1, fy1 = px_to_frame(x1, y0, canvas, 0, frame)  # 右上
    return ((min(fx0, fx1), min(fy0, fy1)), (max(fx0, fx1), max(fy0, fy1)))


def tile_of_canvas(x_px: float, y_px: float, canvas: Canvas, tile_size: int = 256) -> tuple[int, int]:
    """画布像素（任意 z）→ 瓦片坐标。

    **实测修正（G5）**：瓦片网格锚在 latlng=(0,0)，即 tile = floor(canvas_px / 256)，
    与 `tilesOffset` 无关。`tilesOffset` 只影响站点自己的图层摆放（见 geo.md §1.2 注）。
    """
    return (int(x_px // tile_size), int(y_px // tile_size))


def zoom_for_meters_per_px(target_m_per_px: float, frame: str = "genshin-map") -> int:
    """满足 m/px <= target 的最小 zoom（用于 z_min_for_10m 这类推导）。"""
    import math

    k0 = k0_for(frame)
    z = math.ceil(math.log2(k0 / target_m_per_px))
    return z


DEFAULT_FRAME = "genshin-map"
assert DEFAULT_FRAME in FRAMES
