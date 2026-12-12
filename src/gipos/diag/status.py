"""`gipos status`：打印生效配置、profile 适用性、region 表与采集可用性。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..capture.x11 import X11Provider
from ..core.config import Config
from ..core.errors import CaptureError, MapError, ProfileError
from ..maps.regions import load_regions_json
from ..profile.store import load_profile


def collect_status(cfg: Config, region_table: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"config_path": cfg.path, "warnings": list(cfg.warnings)}

    profiles: list[dict[str, Any]] = []
    profile_dir = Path(os.path.expanduser(cfg.profile.dir))
    if profile_dir.is_dir():
        for path in sorted(profile_dir.glob("*.json")):
            try:
                profile = load_profile(path)
            except ProfileError as exc:
                profiles.append({"file": path.name, "ok": False, "error": str(exc)})
                continue
            profiles.append(
                {
                    "file": path.name,
                    "ok": True,
                    "id": profile.id,
                    "roi": profile.roi.to_json(),
                    "client_size": list(profile.client_size),
                    "rotation_mode": profile.rotation_mode,
                    "passed": bool(profile.self_check.get("passed")),
                }
            )
    out["profiles"] = profiles

    if region_table is None:
        candidate = Path(os.path.expanduser(cfg.map.geo_dir)) / "regions.json"
        region_table = cfg.map.region_table or (str(candidate) if candidate.exists() else "")
    table_path = region_table or ""
    if table_path:
        try:
            data, regions = load_regions_json(table_path)
            out["regions"] = {
                "path": table_path,
                "epoch": data.get("epoch"),
                "count": len(regions),
                "enabled": sum(1 for r in regions if r.enabled),
                "ids": [r.id for r in regions],
            }
        except MapError as exc:
            out["regions"] = {"path": table_path, "error": str(exc)}
    else:
        out["regions"] = {"path": None, "note": "尚未生成 regions.json（calibrate --geo，M2）"}

    geo_dir = Path(os.path.expanduser(cfg.map.geo_dir))
    geo_files = sorted(geo_dir.glob("*.json")) if geo_dir.is_dir() else []
    out["geo"] = {"dir": str(geo_dir), "files": [p.name for p in geo_files]}

    capture: dict[str, Any]
    try:
        provider = X11Provider(
            window_hint_regex=cfg.x11.window_hint_regex,
            window_title_regex=cfg.x11.window_title_regex,
            window_id=cfg.x11.window_id,
        )
        win = provider.find_window()
        capture = {"available": True, "window": win.label(), "window_id": win.window}
        provider.close()
    except CaptureError as exc:
        capture = {"available": False, "reason": exc.message, "detail": exc.detail}
    out["capture"] = capture

    out["config"] = cfg.to_dict()
    out["bus"] = {"address": cfg.http.bind}
    return out


def format_status(status: dict[str, Any]) -> str:
    lines = [f"config   : {status['config_path']}"]
    for warning in status.get("warnings") or []:
        lines.append(f"warning  : {warning}")
    cap = status["capture"]
    if cap.get("available"):
        lines.append(f"capture  : ok — {cap['window']}")
    else:
        lines.append(f"capture  : unavailable — {cap.get('reason')}")
    profiles = status.get("profiles") or []
    if not profiles:
        lines.append("profiles : none (run `gipos calibrate`)")
    else:
        lines.append(f"profiles : {len(profiles)}")
        for item in profiles:
            if item.get("ok"):
                lines.append(
                    f"  - {item['id']} roi={item['roi']['w']}x{item['roi']['h']} "
                    f"rotation={item['rotation_mode']} passed={item['passed']}"
                )
            else:
                lines.append(f"  - {item['file']}: REJECTED ({item['error']})")
    regions = status.get("regions") or {}
    if "count" in regions:
        lines.append(
            f"regions  : {regions['count']} (enabled {regions['enabled']}) epoch={regions.get('epoch')}"
        )
    else:
        lines.append(f"regions  : {regions.get('note') or regions.get('error')}")
    lines.append(f"bus      : {status['bus']['address']}")
    return "\n".join(lines)


def print_status(status: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(format_status(status))
