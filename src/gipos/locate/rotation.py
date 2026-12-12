"""方向锁定检测（FR-21 / gates G2）：小地图是否随视角旋转。

做法：把已命中的小地图模板旋转到若干角度，在同一位置重跑 NCC；
若某个非 0° 的角度明显更好，说明玩家用的是「跟随视角」，此时必须停发。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..maps.match import ncc_map


def rotate_image(img: np.ndarray, deg: float) -> np.ndarray:
    """绕图像中心旋转（双线性），输出同尺寸。"""
    if abs(deg) < 1e-6:
        return img
    h, w = img.shape[:2]
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rad = np.deg2rad(deg)
    cos, sin = np.cos(rad), np.sin(rad)
    dx, dy = xx - cx, yy - cy
    sx = cos * dx + sin * dy + cx
    sy = -sin * dx + cos * dy + cy
    x0 = np.floor(sx).astype(np.int32)
    y0 = np.floor(sy).astype(np.int32)
    fx = (sx - x0).astype(np.float32)
    fy = (sy - y0).astype(np.float32)
    x0c = np.clip(x0, 0, w - 1)
    y0c = np.clip(y0, 0, h - 1)
    x1c = np.clip(x0 + 1, 0, w - 1)
    y1c = np.clip(y0 + 1, 0, h - 1)
    src = np.asarray(img, dtype=np.float32)
    top = src[y0c, x0c] * (1 - fx) + src[y0c, x1c] * fx
    bot = src[y1c, x0c] * (1 - fx) + src[y1c, x1c] * fx
    return (top * (1 - fy) + bot * fy).astype(np.float32)


@dataclass
class RotationVerdict:
    locked: bool
    best_deg: float
    score0: float
    score_best: float
    margin: float

    def as_dict(self) -> dict[str, float | bool]:
        return {
            "locked": self.locked,
            "best_deg": self.best_deg,
            "score0": round(self.score0, 4),
            "score_best": round(self.score_best, 4),
            "margin": round(self.margin, 4),
        }


def check_rotation(
    window: np.ndarray,
    template: np.ndarray,
    mask: np.ndarray | None,
    angles_deg: int = 60,
    step_deg: int = 5,
    margin: float = 0.05,
    backend: str = "auto",
) -> RotationVerdict:
    """在给定窗口里比较 0° 与各旋转角度的峰值分数。"""
    score0 = float(ncc_map(window, template, mask=mask, backend=backend)[0].max())
    best_deg, best = 0.0, score0
    for deg in range(step_deg, angles_deg + 1, step_deg):
        for signed in (deg, -deg):
            rotated = rotate_image(template, signed)
            score = float(ncc_map(window, rotated, mask=mask, backend=backend)[0].max())
            if score > best:
                best, best_deg = score, float(signed)
    locked = best_deg == 0.0 and score0 >= 0.6 and (score0 - best if best_deg != 0 else score0) >= 0.0
    # 判定：非 0° 明显更好 → 跟随视角
    rotating = best_deg != 0.0 and (best - score0) > margin
    return RotationVerdict(
        locked=not rotating and score0 >= 0.6,
        best_deg=best_deg,
        score0=score0,
        score_best=best,
        margin=float(best - score0),
    )
