"""把空荧 v3 的「分层地图」chunk 单图栅格化成我们的参考瓦片，并注册成图层。

数据来源：webapp.json 的 plugins[*].overlayConfig
  urlTemplate: https://tiles.yuanshen.site/d/underground/<ver>/{{chunkValue}}.png
  overlays[].children[].chunks[] = {value, bounds: [[lat,lng],[lat,lng]]}

坐标：站点 latlng 里 lat=x/k0、lng=-y/k0（与 leaflet-web 适配器同一套 CRS），
      bounds 的 lat 跨度为 x 跨度、lng 跨度为 y 跨度；图片左上角 = (最小 lat, 最小 lng)。
      实测 chunk 图 ≈1 m/px，bounds 与像素数对得上。
输出：
  var/tiles-ref/<epoch>/<rid>/z-1/、z0/   （256px 瓦片，无扩展名，RGBA→RGB）
  var/geo/regions.json 追加 region 条目（id=layered_<插件名>）
用法：
  python3 bench/build_layered.py [--only A:ZD:ZHIDONG1] [--no-register]
"""

from __future__ import annotations

import argparse
import io
import json
import re
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

K0 = 0.7489
CX, CY = 3568.0, 6969.0
TILE = 256
WEBAPP = Path("var/tmp/webapp.json")


def frame_px(x: float, y: float, z: int) -> tuple[float, float]:
    s = 2.0**z
    return (x / K0 + CX) * s, (-y / K0 + CY) * s


def load_webapp() -> dict:
    if WEBAPP.exists():
        try:
            return json.loads(WEBAPP.read_text(encoding="utf-8"))
        except Exception:
            pass
    with urllib.request.urlopen("https://assets.yuanshen.site/webapp.json", timeout=25) as r:
        data = r.read()
    WEBAPP.parent.mkdir(parents=True, exist_ok=True)
    WEBAPP.write_bytes(data)
    return json.loads(data)


def slug(key: str) -> str:
    return "layered_" + re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


def fetch_chunk(url: str, cache: Path) -> bytes:
    if cache.exists() and cache.stat().st_size > 200:
        return cache.read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 gipos"})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


def blend_into(tiles: dict, z: int, px0: int, py0: int, rgba: np.ndarray) -> None:
    """把 RGBA 图贴到 (px0,py0) 起的瓦片字典里（alpha 合成）。"""
    h, w = rgba.shape[:2]
    tx0, tx1 = px0 // TILE, (px0 + w - 1) // TILE
    ty0, ty1 = py0 // TILE, (py0 + h - 1) // TILE
    rgb = rgba[..., :3].astype(np.float32)
    a = (rgba[..., 3:4].astype(np.float32)) / 255.0
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            key = (z, tx, ty)
            dst = tiles.get(key)
            if dst is None:
                dst = np.zeros((TILE, TILE, 4), np.float32)
                tiles[key] = dst
            x0 = max(px0, tx * TILE)
            x1 = min(px0 + w, (tx + 1) * TILE)
            y0 = max(py0, ty * TILE)
            y1 = min(py0 + h, (ty + 1) * TILE)
            if x1 <= x0 or y1 <= y0:
                continue
            sub = rgb[y0 - py0 : y1 - py0, x0 - px0 : x1 - px0]
            sa = a[y0 - py0 : y1 - py0, x0 - px0 : x1 - px0]
            d = dst[y0 - ty * TILE : y1 - ty * TILE, x0 - tx * TILE : x1 - tx * TILE]
            da = d[..., 3:4] / 255.0
            out_a = sa + da * (1.0 - sa)
            out_rgb = (sub * sa + d[..., :3] * da * (1.0 - sa)) / np.maximum(out_a, 1e-6)
            d[..., :3] = out_rgb
            d[..., 3:4] = out_a * 255.0


def build_plugin(key: str, plugin: dict, ref_root: Path, cache: Path) -> dict | None:
    oc = plugin.get("overlayConfig") or {}
    tpl = oc.get("urlTemplate")
    overlays = oc.get("overlays") or []
    if not tpl or not overlays:
        return None
    chunks = []
    for o in overlays:
        for c in o.get("children") or []:
            for ch in c.get("chunks") or []:
                if ch.get("value") and ch.get("bounds"):
                    chunks.append(ch)
    if not chunks:
        return None
    tiles: dict = {}
    bb = [1e18, 1e18, -1e18, -1e18]
    n_img = 0
    for ch in chunks:
        val = ch["value"]
        url = tpl.replace("{{chunkValue}}", val)
        try:
            data = fetch_chunk(url, cache / f"{val}.png")
            im = Image.open(io.BytesIO(data)).convert("RGBA")
        except Exception as exc:
            print(f"    chunk {val} 下载失败: {exc}")
            continue
        (lat0, lng0), (lat1, lng1) = ch["bounds"]
        lat0, lat1 = min(lat0, lat1), max(lat0, lat1)
        lng0, lng1 = min(lng0, lng1), max(lng0, lng1)
        # frame: x=lat*k0 ; y=-lng*k0（lng 小的是北/上）
        x0, x1 = lat0 * K0, lat1 * K0
        y_top, y_bot = -lng0 * K0, -lng1 * K0
        bb[0] = min(bb[0], x0); bb[1] = min(bb[1], y_bot)
        bb[2] = max(bb[2], x1); bb[3] = max(bb[3], y_top)
        for z in (-1, 0):
            px0, py0 = frame_px(x0, y_top, z)
            pw = (x1 - x0) / K0 * (2.0**z)
            ph = (y_top - y_bot) / K0 * (2.0**z)
            w, h = max(1, int(round(pw))), max(1, int(round(ph)))
            arr = np.asarray(im.resize((w, h), Image.LANCZOS))
            blend_into(tiles, z, int(round(px0)), int(round(py0)), arr)
        n_img += 1
    if n_img == 0:
        return None
    rid = slug(key)
    base = ref_root / rid
    for (z, tx, ty), rgba in tiles.items():
        p = base / f"z{z}" / f"{tx}_{ty}"
        p.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.clip(rgba[..., :3], 0, 255).astype(np.uint8), "RGB").save(p, format="PNG")
    region = {
        "id": rid, "site_key": key, "code": rid, "extend": None,
        "center": [CX, CY], "size": [30370.0, 26624.0], "tiles_offset": [-17408.0, -10240.0],
        "bbox_frame": [list(bb[:2]), list(bb[2:])], "bbox_source": "bounds",
        "aliases": [], "overlaps": ["teyvat"], "cave_mask": False,
        "span_candidates": [180.0, 150.0, 200.0, 120.0, 360.0, 30.0], "enabled": True,
        "zoom_range": [-3, 0], "default": False,
        "cold": {"steps": ["tiled_gray"], "span": 180.0, "search_z": -1, "confirm_z": None,
                 "conf_min": 0.55, "ratio_min": 1.0, "track_z": -1, "track_mode": "gray",
                 "layered": True},
    }
    print(f"  {key} → {rid}: {n_img} chunks, {len(tiles)} tiles, bbox {[round(v) for v in bb]}")
    return region


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None, help="只处理这个 plugin key（如 A:ZD:ZHIDONG1）")
    ap.add_argument("--no-register", action="store_true")
    ap.add_argument("--epoch", default=None)
    args = ap.parse_args()
    import sys

    sys.path.insert(0, "src")
    from gipos.maps.regions import load_regions_json, save_regions

    table, regions = load_regions_json("var/geo/regions.json")
    epoch = args.epoch or str(table["epoch"])
    ref_root = Path("var/tiles-ref") / epoch
    cache = Path("var/tmp/layered")
    webapp = load_webapp()
    added = []
    for key, plugin in (webapp.get("plugins") or {}).items():
        if args.only and key != args.only:
            continue
        if not ((plugin.get("overlayConfig") or {}).get("overlays")):
            continue
        print(key)
        reg = build_plugin(key, plugin, ref_root, cache)
        if reg:
            added.append(reg)
    print(f"完成：{len(added)} 个分层图层")
    if args.no_register:
        return
    have = {r["id"] for r in table["regions"]}
    table["regions"] = [r for r in table["regions"] if r["id"] not in {a["id"] for a in added}]
    table["regions"].extend(added)
    save_regions("var/geo/regions.json", table)
    print(f"regions.json: {len(table['regions'])} 个图层（新增/替换 {len(added)}）")


if __name__ == "__main__":
    main()
