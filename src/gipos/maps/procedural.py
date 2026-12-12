"""程序化纹理与「假瓦片」provider：无网络、无游戏也能跑通定位链路。

纹理定义在 **frame 米坐标**上，所以瓦片、画布、合成小地图三者天然一致——
测试因此能验证几何链路（tile ↔ canvas ↔ frame ↔ 小地图），而不只是「两张一样的图」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from ..core.errors import MapError
from .tiles import TILE_SIZE
from .regions import Region


def _hash01(ix: np.ndarray, iy: np.ndarray, seed: int) -> np.ndarray:
    """整数格点 → [0,1) 的确定性伪随机值（无周期性）。"""
    x = np.asarray(ix, dtype=np.uint64)
    y = np.asarray(iy, dtype=np.uint64)
    h = (x * np.uint64(374761393) + y * np.uint64(668265263) + np.uint64(seed * 2654435761 + 1)) & np.uint64(0xFFFFFFFF)
    h = ((h ^ (h >> np.uint64(13))) * np.uint64(1274126177)) & np.uint64(0xFFFFFFFF)
    h = (h ^ (h >> np.uint64(16))) & np.uint64(0xFFFFFFFF)
    return (h & np.uint64(0xFFFFFF)).astype(np.float32) / np.float32(16777216.0)


def _value_noise(x: np.ndarray, y: np.ndarray, cell: float, seed: int) -> np.ndarray:
    """双线性 + smoothstep 的值噪声：连续、无周期。"""
    fx = x / cell
    fy = y / cell
    i0 = np.floor(fx).astype(np.int64)
    j0 = np.floor(fy).astype(np.int64)
    tx = (fx - i0).astype(np.float32)
    ty = (fy - j0).astype(np.float32)
    tx = tx * tx * (3 - 2 * tx)
    ty = ty * ty * (3 - 2 * ty)
    h00 = _hash01(i0, j0, seed)
    h10 = _hash01(i0 + 1, j0, seed)
    h01 = _hash01(i0, j0 + 1, seed)
    h11 = _hash01(i0 + 1, j0 + 1, seed)
    top = h00 * (1 - tx) + h10 * tx
    bot = h01 * (1 - tx) + h11 * tx
    return top * (1 - ty) + bot * ty


def texture(
    fx: float | np.ndarray, fy: float | np.ndarray, variant: int = 0
) -> np.ndarray:
    """确定性、无周期的平滑地形（米 → 0..255 灰度）。

    三个八度（400 / 100 / 25 m）+ 少量地标。**必须无周期**：早期版本用 120 m 网格，
    导致 360 m 模板每隔 3 个地标就自相关一次，定位会稳定地错到 3.4 km 外（实测）。
    """
    x = np.asarray(fx, dtype=np.float32)
    y = np.asarray(fy, dtype=np.float32)
    seed0 = 1 + variant * 17
    v = 128.0
    v = v + 46.0 * (_value_noise(x, y, 400.0, seed0) - 0.5)
    v = v + 30.0 * (_value_noise(x, y, 100.0, seed0 + 1) - 0.5)
    v = v + 16.0 * (_value_noise(x, y, 25.0, seed0 + 2) - 0.5)
    if variant:
        # 变体图层：多一层 10 m 细节，模拟"同一块地面的另一套贴图"
        v = v + 10.0 * (_value_noise(x, y, 10.0, seed0 + 3) - 0.5)
    # 稀疏地标（400 m 格点上抖动放置），提供强特征且不周期
    gx = np.floor(x / 400.0)
    gy = np.floor(y / 400.0)
    jx = _hash01(gx.astype(np.int64), gy.astype(np.int64), 7 + variant * 31)
    jy = _hash01(gx.astype(np.int64), gy.astype(np.int64), 8 + variant * 31)
    cx = (gx + 0.5 + 0.3 * (jx - 0.5)) * 400.0
    cy = (gy + 0.5 + 0.3 * (jy - 0.5)) * 400.0
    v = v + 70.0 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * 9.0**2))
    return np.clip(v, 0, 255)


def grid_of_tile(
    region: Region, z: int, tx: int, ty: int
) -> tuple[np.ndarray, np.ndarray]:
    """返回该瓦片内每个像素对应的 frame 坐标（米），形状 (256, 256)。

    瓦片 (tx,ty) 覆盖 native 画布像素 [t*256, (t+1)*256)；画布像素 = (latlng+center)·2^z。
    """
    from .geo import k0_for

    px = tx * TILE_SIZE + np.arange(TILE_SIZE, dtype=np.float32) + 0.5
    py = ty * TILE_SIZE + np.arange(TILE_SIZE, dtype=np.float32) + 0.5
    X, Y = np.meshgrid(px, py)
    scale = float(2 ** z)
    lat = X / scale - region.center[0]
    lng = Y / scale - region.center[1]
    k0 = k0_for()
    return k0 * lat, -k0 * lng


def render_tile(region: Region, z: int, tx: int, ty: int, variant: int = 0) -> np.ndarray:
    fx, fy = grid_of_tile(region, z, tx, ty)
    g = texture(fx, fy, variant)
    return np.repeat(g[:, :, None], 3, axis=2).astype(np.uint8)


class ProceduralTileProvider:
    """与 TileProvider 同形的接口子集：只给已就绪的瓦片，没有网络。"""

    def __init__(
        self,
        regions: dict[str, Region],
        epoch: str = "proc",
        variants: dict[str, int] | None = None,
    ) -> None:
        self.regions = regions
        self.epoch = epoch
        self.variants = dict(variants or {})
        self.fetched = 0

    def _region(self, region_id: str) -> Region:
        try:
            return self.regions[region_id]
        except KeyError as exc:
            raise MapError(f"unknown region: {region_id}") from exc

    def tile_nowait(self, region_id: str, z: int, x: int, y: int) -> np.ndarray:
        self.fetched += 1
        return render_tile(self._region(region_id), z, x, y, self.variants.get(region_id, 0))

    def tile_blocking(self, region_id: str, z: int, x: int, y: int, timeout: float = 1.0) -> np.ndarray:
        return self.tile_nowait(region_id, z, x, y)

    def prefetch(self, region_id: str, z: int, tiles) -> None:
        return None

    def close(self) -> None:
        return None

    def describe(self) -> dict[str, Any]:
        return {"provider": "procedural", "epoch": self.epoch, "fetched": self.fetched}


@dataclass(frozen=True)
class RenderSpec:
    span_m: float = 360.0
    diameter_px: int = 218
    noise_sigma: float = 1.0
    blur_px: int = 0


def render_minimap(
    truth: tuple[float, float],
    region: Region,
    spec: RenderSpec,
    mask: np.ndarray | None = None,
    variant: int = 0,
) -> np.ndarray:
    """按 frame 坐标渲染一块「小地图」：真值在图像正中。"""
    d = spec.diameter_px
    m_per_px = spec.span_m / d
    half = (d - 1) / 2.0
    idx = np.arange(d, dtype=np.float32) - half
    xs = truth[0] + idx[None, :] * m_per_px
    ys = truth[1] - idx[:, None] * m_per_px  # 行向下 = 向南
    g = texture(xs, ys, variant)
    rng = np.random.default_rng(0)
    if spec.noise_sigma > 0:
        g = g + rng.normal(0.0, spec.noise_sigma, g.shape)
    return np.repeat(np.clip(g, 0, 255)[:, :, None], 3, axis=2).astype(np.uint8)


def minimap_mask(diameter: int, ring: tuple[float, float] = (0.20, 0.85)) -> np.ndarray:
    yy, xx = np.mgrid[0:diameter, 0:diameter]
    cx = cy = (diameter - 1) / 2.0
    r = np.hypot(xx - cx, yy - cy) / (diameter / 2.0)
    keep = (r >= ring[0]) & (r <= ring[1])
    return (keep * 255).astype(np.uint8)
