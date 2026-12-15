"""profile：标定产物的读写、完整性校验、适用性校验。

格式见 docs/capture.md §5.1；篡改/过期判定见 §5.1 规则与 FR-15。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..core.errors import ProfileError
from ..core.events import EventLog

PROFILE_VERSION = 1
ROTATION_MODES = ("fixed", "follow", "unknown")
WINDOW_MODES = ("borderless", "windowed")


@dataclass(frozen=True)
class Roi:
    x: int
    y: int
    w: int
    h: int

    @property
    def area(self) -> int:
        return self.w * self.h

    def within(self, width: int, height: int) -> bool:
        return self.x >= 0 and self.y >= 0 and self.x + self.w <= width and self.y + self.h <= height

    def to_json(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass
class Profile:
    id: str
    roi: Roi
    client_size: tuple[int, int]
    window_mode: str = "borderless"
    region_default: str = "teyvat"
    ui_scale: float | None = None
    diameter_px: int = 0
    usable_ring: tuple[float, float] = (0.20, 0.85)
    span_m: float | None = None          # 小地图视野（米）：随分辨率/UI 比例变化（实测 291px→120m，218px→360m）
    rotation_mode: str = "unknown"
    rotation_checked_at: str | None = None
    mask_path: str = "mask.png"
    mask_coverage: float = 0.0
    game_version_hint: str = ""
    window_hint: str = ""
    epoch_at_creation: str = ""
    provider: str = "x11"
    geo_version: int = 1
    self_check: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    dir: Path | None = None

    # ---------- 派生 ----------

    def to_json(self) -> dict[str, Any]:
        return {
            "profile_version": PROFILE_VERSION,
            "id": self.id,
            "created_at": self.created_at or _now(),
            "applies_to": {
                "client_size": list(self.client_size),
                "window_mode": self.window_mode,
                "region_default": self.region_default,
                "ui_scale": self.ui_scale,
            },
            "capture": {"provider": self.provider, "roi": self.roi.to_json()},
            "minimap": {
                "diameter_px": self.diameter_px or self.roi.w,
                "usable_ring": list(self.usable_ring),
                "span_m": self.span_m,
                "rotation_mode": self.rotation_mode,
                "rotation_checked_at": self.rotation_checked_at,
            },
            "mask": {"path": self.mask_path, "coverage": round(self.mask_coverage, 4)},
            "provenance": {
                "game_version_hint": self.game_version_hint,
                "window_hint": self.window_hint,
                "epoch_at_creation": self.epoch_at_creation,
            },
            "self_check": self.self_check,
            "map": {"provider": "yuanshen-tiles", "geo_version": self.geo_version},
        }

    def applies_to(self, client_size: tuple[int, int], window_mode: str | None = None) -> bool:
        if tuple(client_size) != tuple(self.client_size):
            return False
        if window_mode is not None and window_mode != self.window_mode:
            return False
        return True


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def canonical_json(data: Mapping[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def integrity_of(data: Mapping[str, Any]) -> str:
    body = {k: v for k, v in data.items() if k != "integrity"}
    return hashlib.sha256(canonical_json(body)).hexdigest()


def save_profile(profile: Profile, directory: str | Path | None = None) -> Path:
    base = Path(os.path.expanduser(str(directory or profile.dir or "~/.config/gipos/profiles")))
    base.mkdir(parents=True, exist_ok=True)
    data = profile.to_json()
    data["integrity"] = {"algo": "sha256", "value": integrity_of(data)}
    path = base / f"{profile.id}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    profile.dir = base
    return path


def load_profile(
    path: str | Path,
    log: EventLog | None = None,
    verify_integrity: bool = True,
) -> Profile:
    target = Path(os.path.expanduser(str(path)))
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProfileError(f"cannot read profile {target}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(f"bad JSON in {target}: {exc}") from exc

    _check_version(data, target)
    if verify_integrity:
        _check_integrity(data, target)

    applies = data.get("applies_to") or {}
    capture = data.get("capture") or {}
    roi_data = capture.get("roi") or {}
    minimap = data.get("minimap") or {}
    mask = data.get("mask") or {}
    prov = data.get("provenance") or {}
    payload = data.get("map") or {}

    try:
        roi = Roi(
            x=int(roi_data["x"]),
            y=int(roi_data["y"]),
            w=int(roi_data["w"]),
            h=int(roi_data["h"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProfileError(f"{target}: capture.roi is invalid: {exc}") from exc

    client = applies.get("client_size") or [0, 0]
    profile = Profile(
        id=str(data.get("id") or target.stem),
        roi=roi,
        client_size=(int(client[0]), int(client[1])),
        window_mode=str(applies.get("window_mode") or "borderless"),
        region_default=str(applies.get("region_default") or "teyvat"),
        ui_scale=applies.get("ui_scale"),
        diameter_px=int(minimap.get("diameter_px") or roi.w),
        usable_ring=tuple(float(v) for v in (minimap.get("usable_ring") or (0.20, 0.85))),  # type: ignore[arg-type]
        span_m=(float(minimap["span_m"]) if minimap.get("span_m") is not None else None),
        rotation_mode=str(minimap.get("rotation_mode") or "unknown"),
        rotation_checked_at=minimap.get("rotation_checked_at"),
        mask_path=str(mask.get("path") or "mask.png"),
        mask_coverage=float(mask.get("coverage") or 0.0),
        game_version_hint=str(prov.get("game_version_hint") or ""),
        window_hint=str(prov.get("window_hint") or ""),
        epoch_at_creation=str(prov.get("epoch_at_creation") or ""),
        provider=str(capture.get("provider") or "x11"),
        geo_version=int(payload.get("geo_version") or 1),
        self_check=dict(data.get("self_check") or {}),
        created_at=str(data.get("created_at") or ""),
        dir=target.parent,
    )
    _validate_semantics(profile, target)

    if log is not None:
        log.emit("profile.loaded", id=profile.id, roi=f"{roi.w}x{roi.h}")
    return profile


def _check_version(data: Mapping[str, Any], path: Path) -> None:
    version = data.get("profile_version")
    if version != PROFILE_VERSION:
        raise ProfileError(f"{path}: unsupported profile_version {version!r} (expect {PROFILE_VERSION})")


def _check_integrity(data: Mapping[str, Any], path: Path) -> None:
    integrity = data.get("integrity") or {}
    if integrity.get("algo") != "sha256" or not integrity.get("value"):
        raise ProfileError(f"{path}: missing integrity block — profile was hand-edited, please re-calibrate")
    expected = integrity_of(data)
    if str(integrity["value"]) != expected:
        raise ProfileError(f"{path}: integrity mismatch — profile was modified, please re-calibrate")


def _validate_semantics(profile: Profile, path: Path) -> None:
    roi = profile.roi
    if roi.w != roi.h and abs(roi.w - roi.h) > 2:
        raise ProfileError(f"{path}: roi must be square (±2 px), got {roi.w}x{roi.h}")
    if not 128 <= roi.w <= 768:
        raise ProfileError(f"{path}: roi.w must be in [128, 768], got {roi.w}")
    if profile.client_size != (0, 0) and not roi.within(*profile.client_size):
        raise ProfileError(
            f"{path}: roi {roi.to_json()} out of client area {profile.client_size}"
        )
    if profile.rotation_mode not in ROTATION_MODES:
        raise ProfileError(f"{path}: minimap.rotation_mode must be one of {ROTATION_MODES}")
    if not 0.0 <= profile.mask_coverage <= 1.0:
        raise ProfileError(f"{path}: mask.coverage must be in [0, 1]")
    ring = profile.usable_ring
    if not (0.0 <= ring[0] < ring[1] <= 1.0):
        raise ProfileError(f"{path}: minimap.usable_ring must be increasing within [0, 1]")


def check_against(
    profile: Profile,
    client_size: tuple[int, int],
    epoch: str | None,
    log: EventLog | None = None,
) -> None:
    """加载后的运行时校验：适用性 + 底图版本（FR-4 / FR-15）。"""
    if not profile.applies_to(client_size):
        reason = f"profile {profile.id} is for {profile.client_size}, window is {tuple(client_size)}"
        if log is not None:
            log.emit("profile.rejected", reason=reason)
        raise ProfileError(reason)
    if epoch and profile.epoch_at_creation and profile.epoch_at_creation != epoch:
        reason = (
            f"profile {profile.id} was made for map epoch {profile.epoch_at_creation}, "
            f"current is {epoch}; please re-calibrate"
        )
        if log is not None:
            log.emit("profile.rejected", reason=reason)
        raise ProfileError(reason)
