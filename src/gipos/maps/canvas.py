"""把瓦片拼成「画布」：粗层全域画布 + 精层局部窗口。

两层都返回灰度 float32 + 有效性掩膜，并保留「画布像素 ↔ frame」的映射，
这样定位结果可以直接换算回米，不需要再猜偏移。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..core.errors import MapError
from .geo import k0_for
from .regions import Region
from .tiles import TILE_SIZE


def _to_gray(tile: np.ndarray) -> np.ndarray:
    arr = np.asarray(tile)
    if arr.ndim == 3:
        arr = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    return arr.astype(np.float32)


def _downsample(img: np.ndarray, factor: int) -> np.ndarray:
    if factor <= 1:
        return img
    h = img.shape[0] // factor * factor
    w = img.shape[1] // factor * factor
    block = img[:h, :w].reshape(h // factor, factor, w // factor, factor)
    return block.mean(axis=(1, 3), dtype=np.float32)


@dataclass
class CanvasImage:
    region_id: str
    z: int
    image: np.ndarray  # HxW float32 灰度
    valid: np.ndarray  # HxW bool
    origin_px: tuple[float, float]  # image[0,0] 中心在 z 画布上的像素坐标
    tiles_total: int
    tiles_ok: int
    tiles_blank: int = 0

    @property
    def shape(self) -> tuple[int, int]:
        return (self.image.shape[0], self.image.shape[1])

    @property
    def coverage(self) -> float:
        return float(self.valid.mean()) if self.valid.size else 0.0

    def frame_at(self, row: float, col: float, region: Region) -> tuple[float, float]:
        x = self.origin_px[0] + col
        y = self.origin_px[1] + row
        return region.px_to_frame(x, y, self.z)

    def pixel_of(self, fx: float, fy: float, region: Region) -> tuple[float, float]:
        x, y = region.frame_to_px(fx, fy, self.z)
        return (y - self.origin_px[1], x - self.origin_px[0])


def _tile_range(region: Region, z: int, box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """box=(fx0,fy0,fx1,fy1) → 覆盖它的瓦片范围（含端点）。"""
    fx0, fy0, fx1, fy1 = box
    x0, y0 = region.frame_to_px(fx0, fy1, z)
    x1, y1 = region.frame_to_px(fx1, fy0, z)
    tx0, ty0 = int(math.floor(min(x0, x1) / TILE_SIZE)), int(math.floor(min(y0, y1) / TILE_SIZE))
    tx1, ty1 = int(math.floor(max(x0, x1) / TILE_SIZE)), int(math.floor(max(y0, y1) / TILE_SIZE))
    return tx0, ty0, tx1, ty1


def build_canvas(
    region: Region,
    provider,
    z: int,
    *,
    timeout: float = 5.0,
    log=None,
) -> CanvasImage:
    """按 region bbox 拼一张 z 层画布（用于全域粗搜）。"""
    native_z = max(z, min(region.zoom_range))
    factor = int(2 ** (native_z - z))
    if factor < 1 or 2 ** int(round(math.log2(factor))) != factor:
        raise MapError(f"z={z} is not a power-of-two downsample of native {native_z}")
    (fx0, fy0), (fx1, fy1) = region.bbox
    tx0, ty0, tx1, ty1 = _tile_range(region, native_z, (fx0, fy0, fx1, fy1))
    cols = (tx1 - tx0 + 1) * TILE_SIZE // factor
    rows = (ty1 - ty0 + 1) * TILE_SIZE // factor
    image = np.zeros((rows, cols), dtype=np.float32)
    valid = np.zeros((rows, cols), dtype=bool)
    ok = 0
    total = 0
    blank = 0
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            total += 1
            try:
                tile = provider.tile_blocking(region.id, native_z, tx, ty, timeout=timeout)
            except Exception as exc:  # 缺瓦片不是致命错误，标记 invalid 继续
                if log is not None:
                    log.emit("map.tile_missing", z=native_z, x=tx, y=ty, error=str(exc))
                continue
            small = _downsample(_to_gray(tile), factor)
            if small.size and float(small.std()) < 1.0:
                # 纯色瓦片（区域外/占位图）：当作无效，别让它参与匹配（见 docs/localization.md）
                blank += 1
                continue
            r0 = (ty - ty0) * (TILE_SIZE // factor)
            c0 = (tx - tx0) * (TILE_SIZE // factor)
            image[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] = small
            valid[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] = True
            ok += 1
    origin = (
        tx0 * (TILE_SIZE // factor) + 0.5,
        ty0 * (TILE_SIZE // factor) + 0.5,
    )
    # 裁到有效内容的 bbox：外面那些黑区只是"地图没画到的地方"，
    # 占着 80% 的像素会让 NCC 的 FFT 白算（origin 跟着平移，坐标不受影响）
    if valid.any():
        rr = np.where(valid.any(axis=1))[0]
        cc = np.where(valid.any(axis=0))[0]
        r0, r1 = int(rr[0]), int(rr[-1]) + 1
        c0, c1 = int(cc[0]), int(cc[-1]) + 1
        if (r1 - r0) * (c1 - c0) < image.size:
            image = image[r0:r1, c0:c1]
            valid = valid[r0:r1, c0:c1]
            origin = (origin[0] + c0, origin[1] + r0)
    if blank and log is not None:
        log.emit("map.tile_blank", z=z, count=blank)
    return CanvasImage(region.id, z, image, valid, origin, total, ok, blank)


def build_window(
    region: Region,
    provider,
    z: int,
    center: tuple[float, float],
    half_px: int,
    *,
    timeout: float = 3.0,
    log=None,
) -> CanvasImage:
    """以 frame 点 center 为中心，拼一块 (2*half_px+1)² 的 z 层窗口（用于精搜）。"""
    native_z = max(z, min(region.zoom_range))
    factor = int(2 ** (native_z - z))
    cx, cy = region.frame_to_px(center[0], center[1], native_z)
    side = 2 * half_px * factor + 1
    tx0 = int(math.floor((cx - side / 2) / TILE_SIZE))
    tx1 = int(math.floor((cx + side / 2) / TILE_SIZE))
    ty0 = int(math.floor((cy - side / 2) / TILE_SIZE))
    ty1 = int(math.floor((cy + side / 2) / TILE_SIZE))
    cols = (tx1 - tx0 + 1) * TILE_SIZE // factor
    rows = (ty1 - ty0 + 1) * TILE_SIZE // factor
    image = np.zeros((rows, cols), dtype=np.float32)
    valid = np.zeros((rows, cols), dtype=bool)
    ok = total = blank = 0
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            total += 1
            try:
                tile = provider.tile_blocking(region.id, native_z, tx, ty, timeout=timeout)
            except Exception as exc:
                if log is not None:
                    log.emit("map.tile_missing", z=native_z, x=tx, y=ty, error=str(exc))
                continue
            small = _downsample(_to_gray(tile), factor)
            if small.size and float(small.std()) < 1.0:
                # 纯色瓦片（区域外/占位图）：当作无效，别让它参与匹配（见 docs/localization.md）
                blank += 1
                continue
            r0 = (ty - ty0) * (TILE_SIZE // factor)
            c0 = (tx - tx0) * (TILE_SIZE // factor)
            image[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] = small
            valid[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] = True
            ok += 1
    origin = (
        tx0 * (TILE_SIZE // factor) + 0.5,
        ty0 * (TILE_SIZE // factor) + 0.5,
    )
    # 裁到请求的 side×side：拼图按整瓦片来，但 NCC 只需这一块窗口
    side_z = side // factor
    cx_z = (cx - (tx0 * TILE_SIZE + 0.5)) / factor + 0.5
    cy_z = (cy - (ty0 * TILE_SIZE + 0.5)) / factor + 0.5
    row0 = int(round(cy_z - side_z / 2.0))
    col0 = int(round(cx_z - side_z / 2.0))
    row0 = max(0, min(row0, max(0, image.shape[0] - side_z)))
    col0 = max(0, min(col0, max(0, image.shape[1] - side_z)))
    image = image[row0 : row0 + side_z, col0 : col0 + side_z].copy()
    valid = valid[row0 : row0 + side_z, col0 : col0 + side_z].copy()
    origin = (origin[0] + col0, origin[1] + row0)
    if blank and log is not None:
        log.emit("map.tile_blank", z=z, count=blank)
    return CanvasImage(region.id, z, image, valid, origin, total, ok, blank)


def crop_window(canvas: CanvasImage, center_px: tuple[float, float], half: int) -> tuple[np.ndarray, np.ndarray, tuple[float, float]]:
    """从画布里裁一块以 (col,row) 为中心的窗口，返回 (image, valid, new_origin_px)。"""
    cy, cx = center_px
    row0 = int(round(cy - half))
    col0 = int(round(cx - half))
    row0 = max(0, min(row0, max(0, canvas.image.shape[0] - (2 * half + 1))))
    col0 = max(0, min(col0, max(0, canvas.image.shape[1] - (2 * half + 1))))
    row1 = min(canvas.image.shape[0], row0 + 2 * half + 1)
    col1 = min(canvas.image.shape[1], col0 + 2 * half + 1)
    return (
        canvas.image[row0:row1, col0:col1],
        canvas.valid[row0:row1, col0:col1],
        (canvas.origin_px[0] + col0, canvas.origin_px[1] + row0),
    )


def build_window_rgb(
    region: Region,
    provider,
    z: int,
    center: tuple[float, float],
    half_px: int,
    *,
    timeout: float = 3.0,
) -> tuple[np.ndarray, tuple[float, float]]:
    """彩色版局部窗口（仅用于颜色决胜）：返回 (HxWx3 float32, origin_px)。

    灰度窗口仍然走 build_window；这里只在 margin 很薄时才调用，成本可控。
    """
    native_z = max(z, min(region.zoom_range))
    factor = int(2 ** (native_z - z))
    cx, cy = region.frame_to_px(center[0], center[1], native_z)
    side = 2 * half_px * factor + 1
    tx0 = int(math.floor((cx - side / 2) / TILE_SIZE))
    tx1 = int(math.floor((cx + side / 2) / TILE_SIZE))
    ty0 = int(math.floor((cy - side / 2) / TILE_SIZE))
    ty1 = int(math.floor((cy + side / 2) / TILE_SIZE))
    cols = (tx1 - tx0 + 1) * TILE_SIZE // factor
    rows = (ty1 - ty0 + 1) * TILE_SIZE // factor
    buf = np.zeros((rows, cols, 3), dtype=np.float32)
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            try:
                tile = provider.tile_blocking(region.id, native_z, tx, ty, timeout=timeout)
            except Exception:
                continue
            small = np.stack([_downsample(tile[:, :, c].astype(np.float32), factor) for c in range(3)], axis=2)
            r0 = (ty - ty0) * (TILE_SIZE // factor)
            c0 = (tx - tx0) * (TILE_SIZE // factor)
            buf[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] = small
    origin = (tx0 * (TILE_SIZE // factor) + 0.5, ty0 * (TILE_SIZE // factor) + 0.5)
    side_z = side // factor
    cx_z = (cx - (tx0 * TILE_SIZE + 0.5)) / factor + 0.5
    cy_z = (cy - (ty0 * TILE_SIZE + 0.5)) / factor + 0.5
    row0 = int(round(cy_z - side_z / 2.0))
    col0 = int(round(cx_z - side_z / 2.0))
    row0 = max(0, min(row0, max(0, buf.shape[0] - side_z)))
    col0 = max(0, min(col0, max(0, buf.shape[1] - side_z)))
    crop = buf[row0 : row0 + side_z, col0 : col0 + side_z].copy()
    return crop, (origin[0] + col0, origin[1] + row0)


def chroma(rgb: np.ndarray) -> np.ndarray:
    """色度归一化 r/(r+g+b), g/(r+g+b)：对整体明暗/色调变化不敏感。"""
    arr = np.asarray(rgb, dtype=np.float32)
    s = arr.sum(axis=2) + 1e-3
    return np.stack([arr[:, :, 0] / s, arr[:, :, 1] / s], axis=2)


def build_canvas_rgb(region: Region, provider, z: int, *, timeout: float = 3.0, log=None) -> tuple[np.ndarray, tuple[float, float]]:
    """整图彩色画布（仅用于色度搜索）：返回 (HxWx3 float32, origin_px)。"""
    native_z = max(z, min(region.zoom_range))
    factor = int(2 ** (native_z - z))
    (fx0, fy0), (fx1, fy1) = region.bbox
    tx0, ty0, tx1, ty1 = _tile_range(region, native_z, (fx0, fy0, fx1, fy1))
    cols = (tx1 - tx0 + 1) * TILE_SIZE // factor
    rows = (ty1 - ty0 + 1) * TILE_SIZE // factor
    buf = np.zeros((rows, cols, 3), dtype=np.float32)
    valid = np.zeros((rows, cols), dtype=bool)
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            try:
                tile = provider.tile_blocking(region.id, native_z, tx, ty, timeout=timeout)
            except Exception:
                continue
            g = _downsample(_to_gray(tile), factor)
            if g.size == 0 or float(g.std()) < 1.0:
                continue
            rgb_small = np.stack([_downsample(tile[:, :, c].astype(np.float32), factor) for c in range(3)], axis=2)
            r0 = (ty - ty0) * (TILE_SIZE // factor); c0 = (tx - tx0) * (TILE_SIZE // factor)
            buf[r0:r0+rgb_small.shape[0], c0:c0+rgb_small.shape[1]] = rgb_small
            valid[r0:r0+rgb_small.shape[0], c0:c0+rgb_small.shape[1]] = True
    origin = (tx0 * (TILE_SIZE // factor) + 0.5, ty0 * (TILE_SIZE // factor) + 0.5)
    if valid.any():
        rr = np.where(valid.any(axis=1))[0]; cc = np.where(valid.any(axis=0))[0]
        r0, r1 = int(rr[0]), int(rr[-1]) + 1; c0, c1 = int(cc[0]), int(cc[-1]) + 1
        buf = buf[r0:r1, c0:c1]; origin = (origin[0] + c0, origin[1] + r0)
    return buf, origin
