"""实地行走记录：直接驱动 Locator（不经 bus/端口），逐帧记录并统计。

用法：python3 bench/walk_record.py --seconds 60 --out var/walk.csv
"""

from __future__ import annotations

import argparse
import csv
import time

from gipos.capture.x11 import X11Provider
from gipos.core.config import load_config
from gipos.locate.engine import Locator
from gipos.maps.regions import load_regions_json
from gipos.maps.tiles import TileProvider
from gipos.profile.store import load_profile


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--out", default="var/walk.csv")
    ap.add_argument("--config", default="var/config.toml")
    ap.add_argument("--profile", default="var/profiles/2560x1440-borderless.json")
    ap.add_argument("--region", default="", help="固定图层 id（默认用 profile 的默认图层）")
    args = ap.parse_args()

    cfg = load_config(args.config)
    prof = load_profile(args.profile)
    table, regions = load_regions_json("var/geo/regions.json")
    by_id = {r.id: r for r in regions}
    default = by_id[args.region] if args.region else next((r for r in regions if r.default), by_id["teyvat"])
    provider = TileProvider(by_id, cfg.map.tile_url_template, cfg.map.level_offset,
                            cfg.map.cache_dir, str(table["epoch"]))
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    loc = Locator(default, provider, prof, cfg.locate, regions=list(by_id.values()))
    t0 = time.perf_counter()
    with open(args.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t", "reason", "conf", "x", "y", "region", "total_ms",
                    "cold_span", "track_span_switch", "local_cold", "local_cold_span"])
        for frame in cap.frames():
            now = time.perf_counter() - t0
            if now > args.seconds:
                break
            t = time.perf_counter()
            r = loc.locate(frame.image)
            dt = (time.perf_counter() - t) * 1000
            w.writerow([round(now, 2), r.reason, round(r.confidence, 3),
                        None if r.x is None else round(r.x, 1),
                        None if r.y is None else round(r.y, 1), r.region, round(dt),
                        r.timings.get("cold_span"), r.timings.get("track_span_switch"),
                        r.timings.get("local_cold"), r.timings.get("local_cold_span")])
            fh.flush()
    cap.close()
    provider.close()
    print(f"写入 {args.out}")


if __name__ == "__main__":
    main()
