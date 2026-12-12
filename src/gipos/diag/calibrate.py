"""`gipos calibrate`：一次标定，产出 profile（ROI + 掩膜 + 自检）。

步骤见 docs/capture.md §5。M1 只做几何自检；方向检测与锚点残差在 M2 补（gate G2/G1）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np

from ..capture.dir import DirProvider
from ..capture.x11 import X11Provider
from ..core.config import Config
from ..core.errors import CaptureError, ConfigError
from ..core.events import EventLog
from ..core.png import read_png, write_png
from ..profile.mask import coverage, geometric_mask, save_mask
from ..profile.store import Profile, Roi, save_profile

BASE_ROI = (59, 15, 218, 218)  # 1080p 桌面 HUD 外接方形（docs/capture.md §5.2）
MIN_SIDE, MAX_SIDE = 128, 768


def candidate_roi(client_w: int, client_h: int) -> Roi:
    """按 Unity CanvasScaler（基准 1920×1080，Expand）外推 ROI。"""
    scale = min(client_w / 1920.0, client_h / 1080.0)
    side = max(MIN_SIDE, min(MAX_SIDE, int(round(BASE_ROI[2] * scale))))
    x = int(round(BASE_ROI[0] * scale))
    y = int(round(BASE_ROI[1] * scale))
    x = max(0, min(x, client_w - side))
    y = max(0, min(y, client_h - side))
    return Roi(x=x, y=y, w=side, h=side)


class CalibrationError(ConfigError):
    pass


def run_calibrate(
    cfg: Config,
    out_dir: str | None = None,
    rotation: str = "unknown",
    game_version: str = "",
    window_mode: str = "borderless",
    log: EventLog | None = None,
    provider_name: str = "x11",
    roi_override: tuple[int, int, int, int] | None = None,
) -> tuple[Profile, Path]:
    profile_dir = Path(os.path.expanduser(out_dir or cfg.profile.dir))
    profile_dir.mkdir(parents=True, exist_ok=True)

    provider: X11Provider | DirProvider
    if provider_name == "dir":
        if not cfg.dir.path:
            raise CalibrationError("capture.dir.path is empty")
        provider = DirProvider(cfg.dir.path, fps=0.0)
        first = sorted(p for p in Path(cfg.dir.path).iterdir() if p.suffix.lower() == ".png")
        if not first:
            raise CalibrationError(f"no PNG frames in {cfg.dir.path}")
        image = read_png(first[0])
        client_size = (image.shape[1], image.shape[0])
        roi = Roi(0, 0, image.shape[1], image.shape[0])
        full = image
        window_label = f"dir:{cfg.dir.path}"
    else:
        provider = X11Provider(
            window_hint_regex=cfg.x11.window_hint_regex,
            window_title_regex=cfg.x11.window_title_regex,
            window_id=cfg.x11.window_id,
        )
        win = provider.find_window()
        full = provider.grab_full(win)
        client_size = (win.width, win.height)
        roi = candidate_roi(*client_size)
        window_label = win.label()
        try:
            provider.close()
        except Exception:
            pass

    if roi_override is not None:
        x, y, w, h = roi_override
        roi = Roi(x=x, y=y, w=w, h=h)
        if not roi.within(*client_size):
            raise CalibrationError(
                f"given ROI {roi.to_json()} does not fit client area {client_size}"
            )
    if not (MIN_SIDE <= roi.w <= MAX_SIDE):
        raise CalibrationError(f"ROI side must be in [{MIN_SIDE}, {MAX_SIDE}], got {roi.w}")

    crop = full[roi.y : roi.y + roi.h, roi.x : roi.x + roi.w]
    if crop.shape[0] != roi.h or crop.shape[1] != roi.w:
        raise CalibrationError("ROI crop failed (out of bounds?)")
    std = float(crop.reshape(-1, 3).astype(np.float32).std())
    blank = std < 1.0

    profile_id = f"{client_size[0]}x{client_size[1]}-{window_mode}"
    mask = geometric_mask(roi.w, roi.h, cave=False)
    cov = coverage(mask)
    mask_path = profile_dir / f"{profile_id}_mask.png"
    save_mask(mask, mask_path)
    write_png(profile_dir / f"{profile_id}_calib_full.png", full)

    checks = [
        {"name": "roi_square", "ok": True, "detail": f"{roi.w}x{roi.h}"},
        {"name": "roi_within", "ok": roi.within(*client_size), "detail": client_size},
        {"name": "not_blank", "ok": not blank, "detail": f"std={std:.2f}"},
        {"name": "mask_coverage", "ok": 0.05 <= cov <= 0.65, "detail": f"{cov:.3f}"},
    ]
    passed = all(c["ok"] for c in checks) and rotation == "fixed"
    profile = Profile(
        id=profile_id,
        roi=roi,
        client_size=client_size,
        window_mode=window_mode,
        region_default="teyvat",
        diameter_px=roi.w,
        rotation_mode=rotation,
        rotation_checked_at=None if rotation == "unknown" else time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        mask_path=mask_path.name,
        mask_coverage=cov,
        game_version_hint=game_version,
        window_hint=window_label if provider_name == "x11" else "dir",
        epoch_at_creation="",
        provider=provider_name,
        self_check={
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "region": "teyvat",
            "regime": "unknown",
            "passed": passed,
            "checks": checks,
            "note": "M1: 方向检测与锚点残差在 M2 补（gate G1/G2）",
        },
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        dir=profile_dir,
    )
    path = save_profile(profile, profile_dir)
    if log is not None:
        log.emit("calibrate.saved", id=profile.id)
    return profile, path


def format_summary(profile: Profile, path: Path, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "id": profile.id,
                "path": str(path),
                "roi": profile.roi.to_json(),
                "client_size": list(profile.client_size),
                "mask_coverage": round(profile.mask_coverage, 4),
                "rotation_mode": profile.rotation_mode,
                "passed": bool(profile.self_check.get("passed")),
                "checks": profile.self_check.get("checks", []),
            },
            ensure_ascii=False,
        )
    lines = [
        f"profile : {profile.id}",
        f"path    : {path}",
        f"window  : {profile.client_size[0]}x{profile.client_size[1]} ({profile.window_mode})",
        f"roi     : {profile.roi.x},{profile.roi.y} {profile.roi.w}x{profile.roi.h}",
        f"mask    : {profile.mask_path} (coverage {profile.mask_coverage:.3f})",
        f"rotation: {profile.rotation_mode}",
        "checks  :",
    ]
    for check in profile.self_check.get("checks", []):
        mark = "ok  " if check["ok"] else "FAIL"
        lines.append(f"  [{mark}] {check['name']}: {check['detail']}")
    lines.append(f"passed  : {profile.self_check.get('passed')}")
    if profile.rotation_mode != "fixed":
        lines.append("提示: 请到 设置→其他→小地图锁定 选『固定方向』，再重新标定以通过自检")
    return "\n".join(lines)
