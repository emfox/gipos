"""region 表：从站点 webapp.json 全量生成，或读写 regions.json。

规则见 docs/geo.md §2.2–§2.5：全部 tiles/plugins 条目入库，不做人工挑选；
能不能用由瓦片探测（enabled）决定。
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.errors import MapError
from . import geo

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# 站点配置缺字段时的兜底（docs/geo.md §1.2）
_FALLBACK = {
    "center": [3568, 6286],
    "size": [12288, 15360],
    "tiles_offset": [0, 0],
    "extension": "png",
}

# 内置别名：站点键 -> 稳定 region id（人工确认一次，之后不再改）
DEFAULT_ALIASES: dict[str, str] = {
    "提瓦特-base0": "teyvat",
    "提瓦特-base1": "teyvat_detail",
    "A:LY:CENGYAN_UG": "chasm_underground",
    "A:NDKL:SY": "enkanomiya",
}

# 默认不启用的条目（待验证，见 q-13）
DEFAULT_DISABLED = {"teyvat_detail"}


@dataclass(frozen=True)
class Region:
    id: str
    site_key: str
    code: str
    extend: str | None
    center: tuple[float, float]
    size: tuple[float, float]
    tiles_offset: tuple[float, float]
    overlaps: tuple[str, ...] = ()
    cave_mask: bool = False
    span_candidates: tuple[float, ...] = (360.0, 120.0)
    enabled: bool = True
    zoom_range: tuple[int, int] = (-3, 0)
    extension: str = "png"
    default: bool = False
    bbox: tuple[tuple[float, float], tuple[float, float]] = ((0.0, 0.0), (0.0, 0.0))
    bbox_source: str = "size"  # bounds | size
    aliases: tuple[str, ...] = ()  # 同图层的其它站点条目 id（被去重合并）
    cold: dict | None = None       # 冷启动流程配置（步骤列表 + 参数），见 docs/localization.md

    # ---- 几何 ----

    @property
    def canvas(self) -> geo.Canvas:
        return geo.Canvas(self.center, self.size, self.tiles_offset)

    def contains(self, x: float, y: float) -> bool:
        (x0, y0), (x1, y1) = self.bbox
        return x0 <= x <= x1 and y0 <= y <= y1

    def px_to_frame(self, x_px: float, y_px: float, z: int) -> tuple[float, float]:
        return geo.px_to_frame(x_px, y_px, self.canvas, z)

    def frame_to_px(self, x: float, y: float, z: int) -> tuple[float, float]:
        return geo.frame_to_px(x, y, self.canvas, z)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "site_key": self.site_key,
            "code": self.code,
            "extend": self.extend,
            "extension": self.extension,
            "center": list(self.center),
            "size": list(self.size),
            "tiles_offset": list(self.tiles_offset),
            "bbox_frame": [list(self.bbox[0]), list(self.bbox[1])],
            "bbox_source": self.bbox_source,
            "aliases": list(self.aliases),
            "overlaps": list(self.overlaps),
            "cave_mask": self.cave_mask,
            "span_candidates": list(self.span_candidates),
            "enabled": self.enabled,
            "zoom_range": list(self.zoom_range),
            "default": self.default,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "Region":
        bbox = data.get("bbox_frame") or [[0.0, 0.0], [0.0, 0.0]]
        return cls(
            id=str(data["id"]),
            site_key=str(data.get("site_key", data["id"])),
            code=str(data["code"]),
            extend=data.get("extend"),
            extension=str(data.get("extension") or "png"),
            center=tuple(float(v) for v in data["center"]),  # type: ignore[arg-type]
            size=tuple(float(v) for v in data["size"]),  # type: ignore[arg-type]
            tiles_offset=tuple(float(v) for v in data["tiles_offset"]),  # type: ignore[arg-type]
            overlaps=tuple(data.get("overlaps") or ()),
            cave_mask=bool(data.get("cave_mask", False)),
            span_candidates=tuple(float(v) for v in data.get("span_candidates") or (360.0, 120.0)),
            cold=data.get("cold") or None,
            enabled=bool(data.get("enabled", True)),
            zoom_range=tuple(data.get("zoom_range") or (-3, 0)),  # type: ignore[arg-type]
            default=bool(data.get("default", False)),
            bbox=(
                (float(bbox[0][0]), float(bbox[0][1])),
                (float(bbox[1][0]), float(bbox[1][1])),
            ),
            bbox_source=str(data.get("bbox_source") or "size"),
            aliases=tuple(data.get("aliases") or ()),
        )


# ---------------------------------------------------------------- webapp.json


def parse_webapp(
    data: Mapping[str, Any],
    aliases: Mapping[str, str] | None = None,
    disabled: Iterable[str] = DEFAULT_DISABLED,
) -> list[Region]:
    """把站点配置解析成 region 列表（全部条目，含未启用者）。"""
    alias_map = dict(DEFAULT_ALIASES)
    if aliases:
        alias_map.update(aliases)
    tiles = data.get("tiles") or {}
    plugins = data.get("plugins") or {}
    if not isinstance(tiles, Mapping) or not isinstance(plugins, Mapping):
        raise MapError("webapp.json: 'tiles'/'plugins' must be objects")

    # 实测（2026-12-12）：地层画布全部在 `tiles`（40 条）；
    # `plugins`（37 条）是地下层级/标记的 UI 元数据（extra/overlay/overlayConfig），
    # 不是画布，绝不能当 region 用。这里只把 tiles 作为 region 来源。
    entries: dict[str, Mapping[str, Any]] = {}
    for key, entry in tiles.items():
        if isinstance(entry, Mapping):
            entries[str(key)] = entry

    disabled_set = set(disabled)
    used: set[str] = set()
    out: list[Region] = []
    for site_key in sorted(entries):
        entry = entries[site_key]
        if entry.get("type") and entry.get("type") != "tiles":
            continue  # 非地图类插件条目
        try:
            geom = resolve_geometry(entry, entries)
        except MapError as exc:
            if "has no code" in str(exc):
                # 站点里有纯几何条目（无 code）→ 无法取瓦片，不入表（q-13 继续跟踪）
                continue
            raise
        region_id = _make_id(site_key, entry, alias_map, used)
        overrides = _override_for(region_id)
        bbox = _bbox_from_entry(entry, geom["canvas"])
        out.append(
            Region(
                id=region_id,
                site_key=site_key,
                code=geom["code"],
                extend=geom["extend"],
                center=geom["canvas"].center,
                size=geom["canvas"].size,
                tiles_offset=geom["canvas"].tiles_offset,
                overlaps=tuple(overrides.get("overlaps", ())),
                cave_mask=bool(overrides.get("cave_mask", False)),
                span_candidates=tuple(overrides.get("span_candidates", (360.0, 120.0))),
                enabled=region_id not in disabled_set,
                zoom_range=tuple(geom["zoom_range"]),  # type: ignore[arg-type]
                extension=geom["extension"],
                default=(site_key == "提瓦特-base0"),
                bbox=bbox,
                bbox_source=geom["bbox_source"],
            )
        )
    if not out:
        raise MapError("webapp.json: no region entries found")
    return _dedupe_by_tileset(out)


def _dedupe_by_tileset(regions: list[Region]) -> list[Region]:
    """同 code + 同几何 = 同一个图层（站点里有大量“子区域视图”，如 a_dq_1），只保留一条。

    保留优先级：有别名 > 被其它条目 extend 的基座 > id 更短。
    """
    groups: dict[tuple[str, tuple[float, float], tuple[float, float]], list[Region]] = {}
    for region in regions:
        key = (region.code, region.center, region.size)
        groups.setdefault(key, []).append(region)
    out: list[Region] = []
    for group in groups.values():
        group.sort(key=lambda r: (0 if r.id in DEFAULT_ALIASES.values() else 1, len(r.id), r.id))
        keep = group[0]
        if len(group) > 1:
            keep = dataclasses.replace(keep, aliases=tuple(sorted(r.id for r in group[1:])))
        out.append(keep)
    out.sort(key=lambda r: r.id)
    return out


# 少量人工确认的语义信息（重叠、洞穴遮罩、span 候选）
_REGION_OVERRIDES: dict[str, dict[str, Any]] = {
    "teyvat": {"span_candidates": (360.0, 120.0)},
    "chasm_underground": {
        "overlaps": ("teyvat",),
        "cave_mask": True,
        "span_candidates": (360.0, 120.0, 180.0),
    },
    "enkanomiya": {"span_candidates": (360.0, 120.0)},
}


def _bbox_from_entry(entry: Mapping[str, Any], canvas: geo.Canvas) -> tuple[tuple[float, float], tuple[float, float]]:
    """region 的 frame 包围盒：优先用站点给的 latlng `bounds`，否则用画布 0..size。"""
    bounds = entry.get("bounds")
    if isinstance(bounds, (list, tuple)) and len(bounds) == 2:
        try:
            (lat0, lng0), (lat1, lng1) = bounds
            k0 = geo.k0_for()
            xs = sorted((k0 * float(lat0), k0 * float(lat1)))
            ys = sorted((-k0 * float(lng0), -k0 * float(lng1)))
            return ((xs[0], ys[0]), (xs[1], ys[1]))
        except (TypeError, ValueError):
            pass
    return geo.canvas_bbox_frame(canvas)


def _override_for(region_id: str) -> dict[str, Any]:
    return _REGION_OVERRIDES.get(region_id, {})


def resolve_geometry(
    entry: Mapping[str, Any], entries: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """沿 extend 链解析 center/size/tilesOffset/code/extension。"""
    chain: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    cur: Mapping[str, Any] | None = entry
    while cur is not None:
        chain.append(cur)
        parent_key = cur.get("extend")
        if not parent_key:
            break
        if parent_key in seen:
            raise MapError(f"webapp.json: extend cycle at {parent_key!r}")
        seen.add(parent_key)
        parent = entries.get(parent_key)
        if parent is None:
            raise MapError(f"webapp.json: missing extend target {parent_key!r}")
        cur = parent

    merged: dict[str, Any] = dict(_FALLBACK)
    for node in reversed(chain):  # 基座先，子条目覆盖
        for key in ("center", "size"):
            if key in node:
                merged[key] = list(node[key])
        if "tilesOffset" in node:
            merged["tiles_offset"] = list(node["tilesOffset"])
        if "extension" in node:
            merged["extension"] = node["extension"]
        if "code" in node:
            merged["code"] = node["code"]
    canvas = geo.Canvas(
        (float(merged["center"][0]), float(merged["center"][1])),
        (float(merged["size"][0]), float(merged["size"][1])),
        (float(merged["tiles_offset"][0]), float(merged["tiles_offset"][1])),
    )
    if "code" not in merged:
        raise MapError(f"webapp.json: entry {entry.get('name') or entry} has no code")
    return {
        "canvas": canvas,
        "code": str(merged["code"]),
        "extend": entry.get("extend"),
        "extension": str(merged["extension"]),
        "zoom_range": (-3, 0),
        "bbox_source": "bounds" if isinstance(entry.get("bounds"), (list, tuple)) else "size",
    }


def _make_id(
    site_key: str, entry: Mapping[str, Any], aliases: Mapping[str, str], used: set[str]
) -> str:
    base = aliases.get(site_key)
    if base is None:
        code = entry.get("code")
        base = _slug(str(code)) if code else _slug(site_key)
    if not base:
        base = "region"
    candidate = base
    n = 2
    while not _ID_RE.match(candidate) or candidate in used:
        candidate = f"{base}_{n}"
        n += 1
        if n > 99:
            raise MapError(f"cannot build a stable id for {site_key!r}")
    used.add(candidate)
    return candidate


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    if not slug or not slug[0].isalnum():
        slug = "r_" + slug
    return slug[:32]


# ---------------------------------------------------------------- regions.json


def build_regions_json(
    regions: Iterable[Region],
    epoch: str,
    site: Mapping[str, Any] | None = None,
    aliases: Mapping[str, str] | None = None,
    k0: float | None = None,
) -> dict[str, Any]:
    return {
        "table_version": 1,
        "epoch": epoch,
        "site": dict(site or {}),
        "k0_m_per_px": float(k0 if k0 is not None else geo.k0_for()),
        "aliases": dict(aliases or DEFAULT_ALIASES),
        "regions": [r.to_json() for r in regions],
    }


def save_regions(path: str | Path, table: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")


def load_regions_json(path: str | Path) -> tuple[dict[str, Any], list[Region]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise MapError(f"cannot read region table {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MapError(f"bad region table {path}: {exc}") from exc
    regions = [Region.from_json(item) for item in data.get("regions", [])]
    if not regions:
        raise MapError(f"region table {path} has no regions")
    return data, regions


def find_candidates(
    regions: Iterable[Region],
    x: float,
    y: float,
    confirmed: str | None = None,
    limit: int = 4,
) -> list[Region]:
    """候选 region：confirmed > 位置命中 > 声明重叠 > 默认。docs/localization.md §7.1"""
    enabled = [r for r in regions if r.enabled]
    by_id = {r.id: r for r in regions}
    picked: list[Region] = []
    seen: set[str] = set()

    def add(region: Region | None) -> None:
        if region is not None and region.enabled and region.id not in seen:
            seen.add(region.id)
            picked.append(region)

    if confirmed:
        add(by_id.get(confirmed))
    for region in enabled:
        if region.contains(x, y):
            add(region)
    if confirmed and confirmed in by_id:
        for other in by_id[confirmed].overlaps:
            add(by_id.get(other))
    for region in enabled:
        if len(picked) >= limit:
            break
        add(region)
    return picked[:limit]
