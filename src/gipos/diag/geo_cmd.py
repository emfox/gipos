"""`gipos calibrate --geo`：拉站点配置、生成 regions.json / geo.json。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..core.config import Config
from ..core.events import EventLog
from ..maps.build import build_geo, fetch_webapp
from ..maps.regions import save_regions


def run_geo_build(
    cfg: Config,
    log: EventLog | None = None,
    probe: bool = True,
    as_json: bool = False,
) -> dict:
    data = fetch_webapp(cfg.map.config_url)
    result = build_geo(
        data,
        config_url=cfg.map.config_url,
        tile_template=cfg.map.tile_url_template,
        level_offset=cfg.map.level_offset,
        probe=probe,
    )
    geo_dir = Path(os.path.expanduser(cfg.map.geo_dir))
    geo_dir.mkdir(parents=True, exist_ok=True)
    regions_path = geo_dir / "regions.json"
    save_regions(regions_path, result.regions_table)
    geo_path = geo_dir / f"{result.geo['epoch']}.json"
    geo_path.write_text(json.dumps(result.geo, ensure_ascii=False, indent=2), encoding="utf-8")

    enabled = [r.id for r in result.regions if r.enabled]
    summary = {
        "epoch": result.geo["epoch"],
        "regions": len(result.regions),
        "enabled": len(enabled),
        "enabled_ids": enabled,
        "regions_path": str(regions_path),
        "geo_path": str(geo_path),
        "probe": result.probe,
    }
    if log is not None:
        for region_id, info in result.probe.items():
            log.emit(
                "map.region_probe",
                region=region_id,
                enabled=info["enabled"],
                zoom_range=info["zoom_range"],
            )
    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"epoch   : {summary['epoch']}")
        print(f"regions : {summary['regions']} (enabled {summary['enabled']})")
        for region_id, info in result.probe.items():
            flag = "on " if info["enabled"] else "off"
            zooms = info["zooms_ok"] or info["zoom_range"]
            print(f"  [{flag}] {region_id:24s} code={info['code']:8s} zooms={zooms}")
        print(f"wrote   : {regions_path}")
        print(f"          {geo_path}")
    return summary
