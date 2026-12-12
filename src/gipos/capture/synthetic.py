"""合成小地图：按 frame 坐标渲染 ROI，真值已知——用于单测与 CI。

详见 docs/testing.md §3.1、docs/capture.md §4.4。
M1 阶段用「程序化地形」代替真实瓦片（瓦片端口在 M2 接入），
接口保持 `render(truth, span_m, diameter_px, ...)`，M2 换后端不影响调用方。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Iterator

import numpy as np

from ..core.frames import get_frame
from ..profile.store import Profile
from .base import Frame, RoiProvider, now


# ---------------------------------------------------------------- 地形


def _terrain(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """确定性的平滑地形（米 → 灰度）。同坐标永远同结果。"""
    v = 128.0
    v = v + 30.0 * np.sin(x / 37.0) * np.cos(y / 53.0)
    v = v + 18.0 * np.sin((x + y) / 11.3)
    v = v + 10.0 * np.cos((x - y) / 7.7)
    # 每 120 m 一个亮地标、每 120 m 一个暗地标：给匹配提供强特征
    gx = np.mod(x, 120.0)
    gy = np.mod(y, 120.0)
    v = v + 60.0 * np.exp(-((gx - 60.0) ** 2 + (gy - 60.0) ** 2) / (2 * 6.0**2))
    v = v - 40.0 * np.exp(-((gx - 20.0) ** 2 + (gy - 30.0) ** 2) / (2 * 4.0**2))
    return v


def _box_blur(image: np.ndarray, radius: int) -> np.ndarray:
    """可分离盒式模糊（O(n)，不依赖 scipy/PIL）。"""
    if radius <= 0:
        return image
    r = int(radius)
    out = image.astype(np.float32)
    window = 2 * r + 1
    for axis in (0, 1):
        cum = np.cumsum(out, axis=axis, dtype=np.float32)
        padded_shape = list(cum.shape)
        padded_shape[axis] += window
        padded = np.zeros(padded_shape, dtype=np.float32)
        inner = [slice(None)] * 2
        inner[axis] = slice(r + 1, r + 1 + cum.shape[axis])
        padded[tuple(inner)] = cum
        tail = [slice(None)] * 2
        tail[axis] = slice(r + 1 + cum.shape[axis], None)
        padded[tuple(tail)] = cum.take([-1], axis=axis)
        hi = [slice(None)] * 2
        hi[axis] = slice(window, None)
        lo = [slice(None)] * 2
        lo[axis] = slice(0, padded.shape[axis] - window)
        out = (padded[tuple(hi)] - padded[tuple(lo)]) / window
    return out


def render(
    x: float,
    y: float,
    diameter_px: int = 218,
    span_m: float = 360.0,
    *,
    noise_sigma: float = 2.0,
    blur_px: int = 0,
    overlay: str = "none",
    seed: int = 0,
    frame: str = "genshin-map",
) -> np.ndarray:
    """渲染一块「假小地图」：真值 (x, y) 位于图像中心。"""
    if diameter_px < 8:
        raise ValueError("diameter_px too small")
    if span_m <= 0:
        raise ValueError("span_m must be positive")
    k0 = get_frame(frame).k0_m_per_px
    _ = k0  # span_m 与 frame 的换算在 M2 接瓦片时使用
    m_per_px = span_m / diameter_px
    half = (diameter_px - 1) / 2.0
    idx = np.arange(diameter_px, dtype=np.float32) - half
    dx = idx[None, :] * m_per_px
    dy = -idx[:, None] * m_per_px  # 图像行向下 = 世界向南
    xs = x + dx
    ys = y + dy
    gray = _terrain(xs, ys)

    rng = np.random.default_rng(seed)
    if noise_sigma > 0:
        gray = gray + rng.normal(0.0, noise_sigma, gray.shape)
    if blur_px > 0:
        gray = _box_blur(gray, blur_px)

    base = np.clip(gray, 0, 255).astype(np.float32)
    rgb = np.stack([base * 0.98, base, base * 0.92], axis=2)
    image = np.clip(rgb, 0, 255).astype(np.uint8)

    if overlay != "none":
        image = _apply_overlay(image, overlay, rng)
    return image


def _apply_overlay(image: np.ndarray, overlay: str, rng: np.random.Generator) -> np.ndarray:
    h, w, _ = image.shape
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    r = min(w, h) / 2.0
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.hypot(xx - cx, yy - cy) / r
    out = image.copy()
    if overlay in ("arrow", "view_cone"):
        # 中心玩家箭头（深色三角，朝上）
        mask = (dist <= 0.20) & (np.abs(xx - cx) <= (cy - yy + 1.0) * 0.6)
        out[mask] = (30, 40, 45)
    if overlay == "quest_ring":
        ring = (dist > 0.62) & (dist < 0.72)
        out[ring] = (240, 180, 60)
    if overlay == "icons":
        for _ in range(12):
            ang = rng.uniform(0, 2 * np.pi)
            rad = rng.uniform(0.25, 0.8) * r
            px, py = cx + rad * np.cos(ang), cy + rad * np.sin(ang)
            dot = (xx - px) ** 2 + (yy - py) ** 2 <= 3.0**2
            out[dot] = (90, 200, 255)
    if overlay == "dark":
        out = (out.astype(np.float32) * 0.15).astype(np.uint8)
    if overlay == "cave":
        vignette = np.clip(1.0 - 0.9 * np.clip((dist - 0.35) / 0.6, 0, 1), 0, 1)
        out = (out.astype(np.float32) * vignette[:, :, None]).astype(np.uint8)
    return out


# ---------------------------------------------------------------- provider


@dataclass(frozen=True)
class SyntheticStep:
    x: float
    y: float
    overlay: str = "none"
    span_m: float = 360.0


class SyntheticProvider(RoiProvider):
    name = "synthetic"

    def __init__(
        self,
        steps: Iterable[SyntheticStep],
        fps: float = 2.0,
        loop: bool = False,
        seed: int = 0,
    ) -> None:
        self.steps = list(steps)
        self.fps = fps
        self.loop = loop
        self.seed = seed
        self._profile: Profile | None = None
        self._closed = False
        self._index = 0

    def open(self, profile: Profile) -> None:
        self._profile = profile
        if not self.steps:
            raise ValueError("synthetic provider needs at least one step")

    def frames(self) -> Iterator[Frame]:
        assert self._profile is not None
        period = 1.0 / self.fps if self.fps > 0 else 0.0
        next_at = now()[0]
        while not self._closed:
            for step in self.steps:
                if self._closed:
                    return
                image = render(
                    step.x,
                    step.y,
                    diameter_px=self._profile.diameter_px,
                    span_m=step.span_m,
                    overlay=step.overlay,
                    seed=self.seed + self._index,
                )
                ts_mono, ts_wall = now()
                self._index += 1
                yield Frame(
                    ts_mono=ts_mono,
                    ts_wall=ts_wall,
                    image=image,
                    meta={
                        "provider": self.name,
                        "client_size": (image.shape[1], image.shape[0]),
                        "roi": (0, 0, image.shape[1], image.shape[0]),
                        "window": None,
                        "index": self._index,
                        "scale_hint": None,
                        "source_path": f"synthetic#{self._index}",
                        "truth": (step.x, step.y),
                    },
                )
                if period > 0:
                    next_at += period
                    sleep_for = next_at - now()[0]
                    if sleep_for > 0:
                        time.sleep(sleep_for)
            if not self.loop:
                return

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "steps": len(self.steps),
            "fps": self.fps,
            "roi": self._profile.roi.to_json() if self._profile else None,
        }

    def close(self) -> None:
        self._closed = True
