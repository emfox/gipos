"""归一化互相关（NCC）匹配内核：numpy 后端（必需）+ OpenCV 后端（可选）。

设计约束：
- **float32 全程**（float64 会让峰值内存翻倍，见 gates.md G9）
- numpy 后端支持任意掩膜；OpenCV 的 `matchTemplate` 不支持掩膜，带掩膜时自动回落 numpy
- 结果形状固定为 `(H-h+1, W-w+1)`，与 OpenCV 一致，两种后端可互换比对

预算（docs/localization.md §9）：z=−6 全域 ≈ 14 ms、z=−4 单层 ≈ 305 ms（故粗搜改两级）、
精层局部 ≈ 13 ms。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from ..core.errors import MapError

BACKENDS = ("numpy", "opencv")


def opencv_available() -> bool:
    try:
        import cv2  # noqa: F401
    except ImportError:
        return False
    return True


def resolve_backend(preferred: str = "auto") -> str:
    """把 auto/具体后端名解析成实际使用的后端。"""
    if preferred not in ("auto", *BACKENDS):
        raise MapError(f"unknown match backend: {preferred!r}")
    if preferred == "auto":
        return "opencv" if opencv_available() else "numpy"
    if preferred == "opencv" and not opencv_available():
        raise MapError("match backend 'opencv' requested but opencv is not installed")
    return preferred


@dataclass(frozen=True)
class MatchConfig:
    backend: str = "auto"
    eps: float = 1e-6

    def resolved(self) -> str:
        return resolve_backend(self.backend)


def to_gray_float(image: np.ndarray) -> np.ndarray:
    """RGB/灰度 → float32 灰度。"""
    arr = np.asarray(image)
    if arr.dtype == np.uint8:
        arr = arr.astype(np.float32)
    elif arr.dtype != np.float32:
        arr = arr.astype(np.float32)
    if arr.ndim == 3:
        if arr.shape[2] < 3:
            arr = arr[:, :, 0]
        else:
            arr = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    if arr.ndim != 2:
        raise MapError(f"expect 2D or 3-channel image, got shape {arr.shape}")
    return np.ascontiguousarray(arr, dtype=np.float32)


def _integral(arr: np.ndarray) -> np.ndarray:
    out = np.zeros((arr.shape[0] + 1, arr.shape[1] + 1), dtype=np.float32)
    out[1:, 1:] = np.cumsum(np.cumsum(arr, axis=0, dtype=np.float32), axis=1, dtype=np.float32)
    return out


def _window_sums(integral: np.ndarray, h: int, w: int) -> np.ndarray:
    return (
        integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]
    )


def _corr(image: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """valid 互相关：out[i,j] = Σ image[i+u, j+v] · kernel[u,v]。"""
    H, W = image.shape
    h, w = kernel.shape
    if h > H or w > W:
        raise MapError(f"template {kernel.shape} larger than image {image.shape}")
    shape = (H + h - 1, W + w - 1)
    spec = np.fft.rfft2(image, s=shape)
    kspec = np.fft.rfft2(kernel, s=shape)
    full = np.fft.irfft2(spec * np.conj(kspec), s=shape)
    return full[: H - h + 1, : W - w + 1]


def ncc_map_numpy(
    image: np.ndarray,
    template: np.ndarray,
    mask: np.ndarray | None = None,
    eps: float = 1e-6,
) -> np.ndarray:
    """掩膜版 FFCNCC（Lewis 的快速归一化互相关），返回 float32 分数图。"""
    img = to_gray_float(image)
    tpl = to_gray_float(template)
    H, W = img.shape
    h, w = tpl.shape
    if h > H or w > W:
        raise MapError(f"template {tpl.shape} larger than image {img.shape}")

    if mask is None:
        m = np.ones_like(tpl, dtype=np.float32)
    else:
        m = np.asarray(mask)
        if m.shape != tpl.shape:
            raise MapError(f"mask shape {m.shape} != template {tpl.shape}")
        m = (m > 127 if m.dtype == np.uint8 else m != 0).astype(np.float32)

    tm = tpl * m
    tsum = float(tm.sum(dtype=np.float64))
    tsum2 = float((tpl * tpl * m).sum(dtype=np.float64))
    area = float(m.sum(dtype=np.float64))
    if area < 1:
        raise MapError("mask selects no pixel")
    # 窗口内为 0 方差时防止除零
    tvar = max(tsum2 - tsum * tsum / area, eps)

    if mask is None:
        s1 = _window_sums(_integral(img), h, w)
        s2 = _window_sums(_integral(img * img), h, w)
        num = _corr(img, tpl)
        wsum = np.float32(area)
        var = s2 - s1 * s1 / wsum
    else:
        num = _corr(img, tm)
        s1 = _corr(img, m)
        s2 = _corr(img * img, m)
        wsum = _window_sums(_integral(m), h, w)
        var = s2 - s1 * s1 / np.maximum(wsum, eps)

    denom = np.sqrt(np.maximum(var, eps) * tvar) + eps
    score = (num - s1 * tsum / np.maximum(wsum, eps)) / denom
    return np.clip(score, -1.0, 1.0).astype(np.float32, copy=False)


def ncc_map_opencv(image: np.ndarray, template: np.ndarray) -> np.ndarray:
    """OpenCV TM_CCOEFF_NORMED（比 numpy 快，但不支持掩膜）。"""
    import cv2

    img = to_gray_float(image)
    tpl = to_gray_float(template)
    score = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    return np.asarray(score, dtype=np.float32)


def ncc_map(
    image: np.ndarray,
    template: np.ndarray,
    mask: np.ndarray | None = None,
    backend: str = "auto",
    eps: float = 1e-6,
) -> tuple[np.ndarray, str]:
    """统一入口：返回 (分数图, 实际后端)。

    带掩膜 + opencv → 回落到 numpy（OpenCV 的 matchTemplate 没有掩膜版本）。
    """
    resolved = resolve_backend(backend)
    if resolved == "opencv" and mask is not None:
        resolved = "numpy"
    if resolved == "opencv":
        return ncc_map_opencv(image, template), "opencv"
    return ncc_map_numpy(image, template, mask=mask, eps=eps), "numpy"


def peak(score: np.ndarray, min_distance: int = 0) -> tuple[float, tuple[int, int]]:
    """返回 (最高分, (y, x))。"""
    idx = int(np.argmax(score))
    y, x = np.unravel_index(idx, score.shape)
    value = float(score[y, x])
    if min_distance > 0:
        # 抑制邻近峰只需要调用方用 margin，这里保持简单
        pass
    return value, (int(y), int(x))


def top_k(score: np.ndarray, k: int = 5, min_distance: int = 8) -> list[tuple[float, tuple[int, int]]]:
    """取前 k 个峰（简易非极大抑制，间距 min_distance）。"""
    flat = score.ravel()
    order = np.argpartition(flat, -min(k * 8, flat.size))[-min(k * 8, flat.size):]
    order = order[np.argsort(flat[order])[::-1]]
    picked: list[tuple[float, tuple[int, int]]] = []
    for idx in order:
        y, x = np.unravel_index(int(idx), score.shape)
        if any(abs(y - py) <= min_distance and abs(x - px) <= min_distance for _, (py, px) in picked):
            continue
        picked.append((float(flat[idx]), (int(y), int(x))))
        if len(picked) >= k:
            break
    return picked


def describe_backends() -> dict[str, Any]:
    return {"auto_resolves_to": resolve_backend("auto"), "opencv": opencv_available()}
