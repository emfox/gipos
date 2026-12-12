"""生成 `regions.json` / `geo.json`：拉站点配置、解析 region、探测瓦片、算派生量。

对应 FR-23 与 gates.md G5/G6/G11。产出物只落在 `map.geo_dir`（默认 ~/.cache/gipos/geo）。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..core.errors import MapError
from . import geo
from .regions import (
    DEFAULT_ALIASES,
    Region,
    build_regions_json,
    parse_webapp,
)
from .tiles import TILE_SIZE, decode_image, sniff_format


def fetch_webapp(url: str, timeout: float = 10.0) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "gipos/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            if resp.status != 200:
                raise MapError(f"HTTP {resp.status} for {url}")
            raw = resp.read()
    except (urllib.error.URLError, OSError) as exc:
        raise MapError(f"cannot fetch {url}: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MapError(f"bad JSON from {url}: {exc}") from exc
    data.setdefault("_raw_sha256", hashlib.sha256(raw).hexdigest())
    return data


def epoch_of(data: Mapping[str, Any]) -> str:
    digest = data.get("_raw_sha256")
    if not digest:
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
    return str(digest)[:8]


def _candidate_tiles(region: Region, z: int, n: int = 3) -> list[tuple[int, int]]:
    """在 region 的 bbox 内均匀取 n×n 个瓦片坐标（用于探测“这块有没有地图内容”）。"""
    (x0, y0), (x1, y1) = region.bbox
    tiles: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for i in range(n):
        for j in range(n):
            fx = x0 + (x1 - x0) * (i + 0.5) / n
            fy = y0 + (y1 - y0) * (j + 0.5) / n
            px, py = region.frame_to_px(fx, fy, z)
            tile = geo.tile_of_canvas(px, py, region.canvas)
            if tile not in seen:
                seen.add(tile)
                tiles.append(tile)
    return tiles


def probe_region(
    region: Region,
    template: str,
    level_offset: int,
    zooms: tuple[int, ...] = (-3, -2, -1, 0),
    opener: Callable[..., Any] | None = None,
    timeout: float = 5.0,
    sample: int = 3,
) -> tuple[bool, tuple[int, int], list[int]]:
    """探测 region 是否有瓦片，以及哪些 zoom 可用。

    实测（G6）：**单块 404 只表示"这块没内容"**（海面/未开放），不代表区域不可用。
    因此在 bbox 内采样 n×n 块，任一可解码即认为该 zoom 可用。
    """
    opener = opener or urllib.request.urlopen
    ok: list[int] = []
    for z in zooms:
        hit = False
        for tx, ty in _candidate_tiles(region, z, sample):
            url = template.format(
                code=region.code, level=z + level_offset, x=tx, y=ty, ext=region.extension
            )
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "gipos/0.1"})
                with opener(request, timeout=timeout) as resp:
                    if getattr(resp, "status", 200) != 200:
                        continue
                    data = resp.read()
                decode_image(data)
                hit = True
                break
            except Exception:
                continue
        if hit:
            ok.append(z)
    if not ok:
        return False, (zooms[0], zooms[-1]), []
    return True, (min(ok), max(ok)), sorted(ok)


@dataclass
class GeoBuildResult:
    regions_table: dict[str, Any]
    geo: dict[str, Any]
    regions: list[Region]
    probe: dict[str, dict[str, Any]]


def build_geo(
    data: Mapping[str, Any],
    config_url: str,
    tile_template: str,
    level_offset: int,
    *,
    probe: bool = True,
    zooms: tuple[int, ...] = (-3, -2, -1, 0),
    opener: Callable[..., Any] | None = None,
    aliases: Mapping[str, str] | None = None,
) -> GeoBuildResult:
    epoch = epoch_of(data)
    regions = parse_webapp(data, aliases=aliases)
    if not regions:
        raise MapError("no usable region in site config")

    probe_report: dict[str, dict[str, Any]] = {}
    patched: list[Region] = []
    for region in regions:
        enabled, zoom_range, ok_zooms = region.enabled, region.zoom_range, []
        if probe:
            enabled, zoom_range, ok_zooms = probe_region(
                region, tile_template, level_offset, zooms=zooms, opener=opener
            )
        probe_report[region.id] = {
            "enabled": enabled,
            "zoom_range": list(zoom_range),
            "zooms_ok": ok_zooms,
            "site_key": region.site_key,
            "code": region.code,
        }
        patched.append(dataclasses.replace(region, enabled=enabled, zoom_range=zoom_range))

    table = build_regions_json(
        patched,
        epoch=epoch,
        site={
            "config_url": config_url,
            "tile_url": tile_template,
            "level_offset": level_offset,
            "zoom_range": list(zooms[:1] + zooms[-1:]),
            "raw_sha256": data.get("_raw_sha256"),
        },
        aliases=aliases or DEFAULT_ALIASES,
    )
    table["regions"] = [
        {**item, "zooms_ok": probe_report[item["id"]]["zooms_ok"]} for item in table["regions"]
    ]

    k0 = geo.k0_for()
    geo_doc = {
        "geo_version": 1,
        "frame": "genshin-map",
        "epoch": epoch,
        "k0_m_per_px": k0,
        "verified": {"v1": False, "v2": False, "v3": False, "v4": False},
        "zoom": {
            "zone_site_zoom": zooms[-1],
            "z_coarse": -4,
            "z_mid": -2,
            "z_fine": -1,
            "z_min_for_10m": geo.zoom_for_meters_per_px(5.0),
        },
        "regions_ref": "regions.json",
        "anchors": [],
    }
    return GeoBuildResult(regions_table=table, geo=geo_doc, regions=patched, probe=probe_report)
