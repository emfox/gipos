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
    """float64 积分图。

    实测教训：画布 950×830 上，float32 的 cumsum 累加到 ~1e9 后精度只剩 ~100，
    局部平方和会出现灾难性抵消，NCC 会在地图任意位置虚高到 1.0（真实数据上遇到）。
    """
    out = np.zeros((arr.shape[0] + 1, arr.shape[1] + 1), dtype=np.float64)
    out[1:, 1:] = np.cumsum(np.cumsum(arr, axis=0, dtype=np.float64), axis=1, dtype=np.float64)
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
    min_std: float = 2.0,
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

    num = num.astype(np.float64, copy=False)
    s1 = s1.astype(np.float64, copy=False)
    s2 = s2.astype(np.float64, copy=False)
    wsum = np.asarray(wsum, dtype=np.float64)
    wsum_safe = np.maximum(wsum, eps)
    var = s2 - s1 * s1 / wsum_safe
    denom = np.sqrt(np.maximum(var, eps) * tvar) + eps
    score = (num - s1 * tsum / wsum_safe) / denom
    # 低纹理门：**窗口和模板**都必须在掩膜内足够有纹理，否则 NCC 没有意义。
    # 真实数据教训：网页地图在区域外返回纯色瓦片（std≈0.4），此时 var 只是噪声，
    # 分母趋近 eps，噪声能把分数顶到 1.0 —— 造成"空白处完美命中"的假位置。
    # 这条门比原来的绝对阈值（var > eps*10）严格得多，且同时约束模板侧。
    min_var = float(min_std) ** 2
    wvar = var / wsum_safe               # 窗口在掩膜内的方差
    tvar_px = tvar / max(area, eps)      # 模板在掩膜内的方差
    informative = (wvar > min_var) & (tvar_px > min_var)
    score = np.where(informative, score, 0.0)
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
    min_std: float = 2.0,
) -> tuple[np.ndarray, str]:
    """统一入口：返回 (分数图, 实际后端)。

    带掩膜 + opencv → 回落到 numpy（OpenCV 的 matchTemplate 没有掩膜版本）。
    """
    resolved = resolve_backend(backend)
    if resolved == "opencv" and mask is not None:
        resolved = "numpy"
    if resolved == "opencv":
        return ncc_map_opencv(image, template), "opencv"
    return ncc_map_numpy(image, template, mask=mask, eps=eps, min_std=min_std), "numpy"


def _prep_mask(mask: np.ndarray | None, tpl: np.ndarray) -> np.ndarray | None:
    if mask is None:
        return None
    m = np.asarray(mask)
    if m.shape != tpl.shape:
        raise MapError(f"mask shape {m.shape} != template {tpl.shape}")
    return (m > 127 if m.dtype == np.uint8 else m != 0).astype(np.float32)


def ncc_map_multi(
    image: np.ndarray,
    templates: list[tuple[np.ndarray, np.ndarray | None]],
    backend: str = "auto",
    eps: float = 1e-6,
    min_std: float = 2.0,
) -> list[tuple[np.ndarray, str]]:
    """一次图像 FFT 复用给多个模板（双尺度档粗搜就靠它）。

    返回 [(score, backend), ...]，顺序与输入一致。OpenCV 后端逐模板调用；
    任一模板带掩膜 → 该模板回落 numpy（掩膜路径的图像 FFT 也在本函数内复用）。
    """
    if not templates:
        return []
    img = to_gray_float(image)
    H, W = img.shape
    resolved = resolve_backend(backend)
    results: list[tuple[np.ndarray, str]] = []
    np_entries: list[int] = []
    for idx, (tpl_raw, mask) in enumerate(templates):
        tpl = to_gray_float(tpl_raw)
        if tpl.shape[0] > H or tpl.shape[1] > W:
            raise MapError(f"template {tpl.shape} larger than image {img.shape}")
        if resolved == "opencv" and mask is None:
            results.append((ncc_map_opencv(img, tpl), "opencv"))
        else:
            results.append((np.empty((0, 0), np.float32), "numpy"))
            np_entries.append(idx)
    if not np_entries:
        return results

    max_h = max(to_gray_float(templates[i][0]).shape[0] for i in np_entries)
    max_w = max(to_gray_float(templates[i][0]).shape[1] for i in np_entries)
    shape = (H + max_h - 1, W + max_w - 1)
    F_img = np.fft.rfft2(img, s=shape)
    needs_sq = any(templates[i][1] is not None for i in np_entries)
    F_img2 = np.fft.rfft2(img * img, s=shape) if needs_sq else None
    int_img = _integral(img)
    int_img2 = _integral(img * img) if not needs_sq else None

    for idx in np_entries:
        tpl = to_gray_float(templates[idx][0])
        h, w = tpl.shape
        area_all = float(h * w)
        m = _prep_mask(templates[idx][1], tpl)
        if m is None:
            tm = tpl
            s1 = _window_sums(int_img, h, w)
            s2 = _window_sums(int_img2, h, w)
            wsum = np.float32(area_all)
            tsum = float(tpl.sum(dtype=np.float64))
            tsum2 = float((tpl * tpl).sum(dtype=np.float64))
            area = area_all
        else:
            tm = tpl * m
            tsum = float(tm.sum(dtype=np.float64))
            tsum2 = float((tpl * tpl * m).sum(dtype=np.float64))
            area = float(m.sum(dtype=np.float64))
            if area < 1:
                raise MapError("mask selects no pixel")
            F_mask = np.fft.rfft2(m, s=shape)
            s1 = np.fft.irfft2(F_img * np.conj(F_mask), s=shape)[: H - h + 1, : W - w + 1]
            s2 = np.fft.irfft2(F_img2 * np.conj(F_mask), s=shape)[: H - h + 1, : W - w + 1]
            wsum = _window_sums(_integral(m), h, w)
        F_tm = np.fft.rfft2(tm, s=shape)
        num = np.fft.irfft2(F_img * np.conj(F_tm), s=shape)[: H - h + 1, : W - w + 1]
        tvar = max(tsum2 - tsum * tsum / area, eps)
        num = num.astype(np.float64, copy=False)
        s1 = np.asarray(s1, dtype=np.float64)
        s2 = np.asarray(s2, dtype=np.float64)
        wsum = np.asarray(wsum, dtype=np.float64)
        var = s2 - s1 * s1 / np.maximum(wsum, eps)
        denom = np.sqrt(np.maximum(var, eps) * tvar) + eps
        score = (num - s1 * tsum / np.maximum(wsum, eps)) / denom
        # 与 ncc_map_numpy 相同的低纹理门：窗口与模板都要有纹理（详见该函数的注释）
        min_var = float(min_std) ** 2
        wvar = var / np.maximum(wsum, eps)
        tvar_px = tvar / max(area, eps)
        score = np.where((wvar > min_var) & (tvar_px > min_var), score, 0.0)
        results[idx] = (np.clip(score, -1.0, 1.0).astype(np.float32, copy=False), "numpy")
    return results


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
