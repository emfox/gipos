"""预下载 z=-1 参考瓦片（冷启动用，离线后不再联网）。

存到 var/tiles-ref/（与缓存同布局），缺块标记同样生效。
用法：python3 bench/prefetch_ref.py --z -1 --workers 16
"""

from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor

from gipos.core.config import load_config
from gipos.maps.regions import load_regions_json
from gipos.maps.tiles import TILE_SIZE, TileProvider


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--z", type=int, default=-1)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--region", default="teyvat")
    ap.add_argument("--out", default="var/tiles-ref")
    ap.add_argument("--no-epoch", action="store_true", help="直接写入 out/z{z}（按图层分目录时用）")
    args = ap.parse_args()
    cfg = load_config("var/config.toml")
    table, regions = load_regions_json("var/geo/regions.json")
    region = next(r for r in regions if r.id == args.region)
    provider = TileProvider(
        {r.id: r for r in regions},
        cfg.map.tile_url_template,
        cfg.map.level_offset,
        args.out,
        "" if args.no_epoch else str(table["epoch"]),
        workers=args.workers,
        log=None,
    )
    (fx0, fy0), (fx1, fy1) = region.bbox
    px0, py0 = region.frame_to_px(fx0, fy0, args.z)
    px1, py1 = region.frame_to_px(fx1, fy1, args.z)
    tx0, tx1 = int(min(px0, px1) // TILE_SIZE), int(max(px0, px1) // TILE_SIZE)
    ty0, ty1 = int(min(py0, py1) // TILE_SIZE), int(max(py0, py1) // TILE_SIZE)
    coords = [(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)]
    print(f"z={args.z} 瓦片 {len(coords)} 张（{tx1-tx0+1}x{ty1-ty0+1}），存到 {args.out}", flush=True)

    ok = missing = err = 0
    t0 = time.perf_counter()

    def fetch(item):
        x, y = item
        try:
            provider.tile_blocking(region.id, args.z, x, y, timeout=15.0)
            return "ok"
        except Exception as exc:
            return "missing" if "404" in str(exc) or "placeholder" in str(exc) else "err"

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, res in enumerate(ex.map(fetch, coords), 1):
            if res == "ok":
                ok += 1
            elif res == "missing":
                missing += 1
            else:
                err += 1
            if i % 200 == 0 or i == len(coords):
                el = time.perf_counter() - t0
                print(f"  {i}/{len(coords)} ok={ok} missing={missing} err={err} "
                      f"{el:.0f}s ({i/el:.1f} 张/s)", flush=True)
    provider.close()
    print(f"完成：ok={ok} missing={missing} err={err}，用时 {time.perf_counter()-t0:.0f}s")


if __name__ == "__main__":
    main()
