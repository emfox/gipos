"""图像工具：灰度、缩放与匹配模板尺寸换算（中立层，供 locate / profile / maps 共用）。"""

from __future__ import annotations

import numpy as np


def to_gray(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb)
    if arr.ndim == 3:
        arr = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    return arr.astype(np.float32)


def _box_mean(img: np.ndarray, f: int) -> np.ndarray:
    if f <= 1:
        return img
    h = img.shape[0] // f * f
    w = img.shape[1] // f * f
    return img[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3), dtype=np.float32)


def resize_bilinear(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    src = np.asarray(img, dtype=np.float32)
    in_h, in_w = src.shape
    if (in_h, in_w) == (out_h, out_w):
        return src.copy()
    ys = (np.arange(out_h, dtype=np.float32) + 0.5) * in_h / out_h - 0.5
    xs = (np.arange(out_w, dtype=np.float32) + 0.5) * in_w / out_w - 0.5
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    fy = (ys - y0)[:, None]
    fx = (xs - x0)[None, :]
    y0c = np.clip(y0, 0, in_h - 1)[:, None]
    y1c = np.clip(y0 + 1, 0, in_h - 1)[:, None]
    x0c = np.clip(x0, 0, in_w - 1)[None, :]
    x1c = np.clip(x0 + 1, 0, in_w - 1)[None, :]
    top = src[y0c, x0c] * (1 - fx) + src[y0c, x1c] * fx
    bot = src[y1c, x0c] * (1 - fx) + src[y1c, x1c] * fx
    return (top * (1 - fy) + bot * fy).astype(np.float32)


def resize_for_match(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    """先整数块均值（抑制混叠）再双线性到目标尺寸。"""
    f = max(1, int(min(img.shape[0] // max(1, out_h), img.shape[1] // max(1, out_w))))
    return resize_bilinear(_box_mean(np.asarray(img, dtype=np.float32), f), out_h, out_w)


def resize_mask(mask: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    m = np.asarray(mask)
    ys = np.clip((np.arange(out_h) + 0.5) * m.shape[0] / out_h, 0, m.shape[0] - 1).astype(int)
    xs = np.clip((np.arange(out_w) + 0.5) * m.shape[1] / out_w, 0, m.shape[1] - 1).astype(int)
    return m[ys[:, None], xs[None, :]]


