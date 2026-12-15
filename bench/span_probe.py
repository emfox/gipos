"""实测某个（分层）区域的 minimap span：截当前 ROI → 各档 span 扫一遍 → 报最优。

用法：
  python3 bench/span_probe.py [--region layered_all] [--spans 20,30,40,60,80,100,120,150,180,200,240,300,360,430] [--save 克什尼克矿区]

--save NAME：把最优 span 记进 var/geo/span_params.json（{地区名: span}），并同步进 regions.json：
  该图层的 span_candidates / cold.span。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "src")

from gipos.capture.x11 import X11Provider  # noqa: E402
from gipos.core.config import load_config  # noqa: E402
from gipos.core.png import write_png  # noqa: E402
from gipos.locate.engine import Locator, to_gray  # noqa: E402
from gipos.maps.regions import load_regions_json  # noqa: E402
from gipos.maps.tiles import TileProvider  # noqa: E402
from gipos.profile import mask as M  # noqa: E402
from gipos.profile.store import load_profile  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="layered_all")
    ap.add_argument("--spans", default="20,30,40,60,80,100,120,150,180,200,240,300,360,430")
    ap.add_argument("--save", default=None, help="把最优 span 记到这个地区名下")
    ap.add_argument("--frame", default=None, help="用已有 PNG 而不是现截")
    args = ap.parse_args()

    cfg = load_config("var/config.toml")
    prof = load_profile("var/profiles/1920x1200-windowed.json")
    table, regions = load_regions_json("var/geo/regions.json")
    by_id = {r.id: r for r in regions}
    region = by_id.get(args.region) or next(r for r in regions if r.id == "teyvat")

    if args.frame:
        from gipos.maps.tiles import decode_image

        rgb = decode_image(Path(args.frame).read_bytes())[::3, ::3].astype(np.uint8)
    else:
        cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=5.0)
        cap.open(prof)
        rgb = np.asarray(next(cap.frames()).image, dtype=np.uint8)
        cap.close()
        write_png("var/probe/span_probe.png", np.repeat(np.repeat(rgb, 3, 0), 3, 1))

    tiles = TileProvider({r.id: r for r in regions}, cfg.map.tile_url_template, cfg.map.level_offset,
                         cfg.map.cache_dir, str(table["epoch"]))
    loc = Locator(by_id["teyvat"], tiles, prof, cfg.locate, regions=list(regions))
    loc.region = region
    loc._rgb = rgb
    loc._frame_mask = M.ui_mask_with_library(rgb).astype(np.uint8) * 255
    g = to_gray(rgb)

    spans = [float(x) for x in args.spans.split(",")]
    rows = []
    for sp in spans:
        out = loc._cold_tiles(g, {}, span=sp)
        if out is None:
            rows.append((0.0, sp, None, None))
            continue
        rows.append((float(out[0]), sp, float(out[1]), float(out[2])))
    rows.sort(reverse=True)
    print(f"region={region.id}  spans={len(spans)}")
    for v, sp, x, y in rows[:8]:
        print(f"  {v:.3f}  span={sp:5.0f}  @({x:.0f},{y:.0f})" if x is not None else f"  {v:.3f}  span={sp:5.0f}  (none)")
    tiles.close()
    if rows and rows[0][0] > 0 and args.save:
        best = rows[0][1]
        path = Path("var/geo/span_params.json")
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[args.save] = best
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"记录：{args.save} → span={best:.0f}（{path}）")


if __name__ == "__main__":
    main()
