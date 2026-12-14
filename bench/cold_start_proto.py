"""冷启动原型：z=-4 有效性 → 只对地块做 z=-1 分块 OpenCV 匹配 → top-k → z=0 确认。

目标：任意位置 10 秒内冷启动。
"""

from __future__ import annotations

import time

import cv2
import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.config import load_config
from gipos.locate.engine import resize_for_match, template_px
from gipos.maps.canvas import build_canvas, build_window
from gipos.maps.match import ncc_map, top_k
from gipos.maps.regions import load_regions_json
from gipos.maps.tiles import TileProvider
from gipos.profile import mask as M
from gipos.profile.store import load_profile

TILE = 3000          # z=-1 每块边长（px）≈4.5 km
SPAN = 120.0


def main() -> None:
    t_all = time.perf_counter()
    cfg = load_config("var/config.toml")
    prof = load_profile("var/profiles/2560x1440-borderless.json")
    table, regions = load_regions_json("var/geo/regions.json")
    region = next(r for r in regions if r.id == "teyvat")
    tiles = TileProvider({r.id: r for r in regions}, cfg.map.tile_url_template, cfg.map.level_offset,
                         cfg.map.cache_dir, str(table["epoch"]))
    # z=-1 走离线参考（预下载），z=-4/z=0 仍用普通缓存
    from gipos.maps.offline import OfflineTileProvider

    ref = OfflineTileProvider(
        {r.id: r for r in regions}, f"var/tiles-ref/{table['epoch']}",
        level_offset=cfg.map.level_offset, log=None,
    )
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    valid = M.ui_mask_with_library(rgb)

    # 1) z=-4 画布：判断哪些区域是陆地（有效像素多）
    t0 = time.perf_counter()
    cv4 = build_canvas(region, tiles, -4)
    print(f"[1] z=-4 画布 {cv4.image.shape} 有效 {cv4.valid.mean():.2f} 用时 {time.perf_counter()-t0:.1f}s")
    step4 = 4  # z=-4 1 px = z=-1 8 px（factor 8）

    # 2) 选块：z=-1 上每 TILE 一块，看对应 z=-4 区域的有效率
    tp1 = template_px(SPAN, -1)
    tpl = resize_for_match(gray, tp1, tp1)
    m1 = resize_for_match(valid.astype(np.float32), tp1, tp1) > 0.5
    tpl_filled = np.where(m1, tpl, np.float32(tpl[m1].mean() if m1.any() else 0)).astype(np.float32)

    # 画布在 z=-1 的像素范围（用 region bbox）
    (fx0, fy0), (fx1, fy1) = region.bbox
    px0, py0 = region.frame_to_px(fx0, fy0, -1)
    px1, py1 = region.frame_to_px(fx1, fy1, -1)
    xs = np.arange(min(px0, px1), max(px0, px1), TILE)
    ys = np.arange(min(py0, py1), max(py0, py1), TILE)
    cands = []
    t0 = time.perf_counter()
    for py in ys:
        for px in xs:
            # 用 z=-4 画布粗判这块有没有陆地
            qx0, qy0 = region.px_to_frame(px, py, -1)
            c4x, c4y = region.frame_to_px(qx0, qy0, -4)
            r4 = int((c4y - cv4.origin_px[1]) / 8)
            c4 = int((c4x - cv4.origin_px[0]) / 8)
            h4 = TILE // 8
            patch = cv4.valid[max(0, r4):r4 + h4, max(0, c4):c4 + h4]
            if patch.size == 0 or patch.mean() < 0.15:
                continue
            cands.append((px, py))
    print(f"[2] 候选块 {len(cands)}/{len(xs)*len(ys)}（陆地过滤）用时 {time.perf_counter()-t0:.2f}s")

    # 3) 每块 z=-1 上匹配
    t0 = time.perf_counter()
    hits = []
    for px, py in cands:
        cx, cy = region.px_to_frame(px + TILE // 2, py + TILE // 2, -1)
        win = build_window(region, ref, -1, (cx, cy), TILE // 2)
        if win.tiles_ok < 4 or win.image.shape[0] <= tp1 or win.image.shape[1] <= tp1:
            continue
        res = cv2.matchTemplate(win.image, tpl_filled, cv2.TM_CCOEFF_NORMED)
        _mn, mx, _mnl, ml = cv2.minMaxLoc(res)
        fx, fy = region.px_to_frame(win.origin_px[0] + ml[0] + tp1 / 2,
                                    win.origin_px[1] + ml[1] + tp1 / 2, -1)
        hits.append((mx, fx, fy))
    hits.sort(reverse=True)
    print(f"[3] z=-1 分块匹配 {len(hits)} 块用时 {time.perf_counter()-t0:.1f}s")
    for h in hits[:5]:
        print(f"    conf={h[0]:.3f} @ ({h[1]:.0f},{h[2]:.0f})")

    # 4) z=0 确认
    t0 = time.perf_counter()
    tp0 = template_px(SPAN, 0)
    tpl0 = resize_for_match(gray, tp0, tp0)
    m0 = resize_for_match(valid.astype(np.float32), tp0, tp0).astype(np.float32)
    best = None
    for _v, fx, fy in hits[:5]:
        win = build_window(region, tiles, 0, (fx, fy), tp0 // 2 + 40)
        if win.tiles_ok == 0:
            continue
        sc, _ = ncc_map(win.image, tpl0, mask=m0, min_std=2.0)
        v, (r, c) = top_k(sc, 1, 0)[0]
        cand = (float(v), region.px_to_frame(win.origin_px[0] + c + tp0 / 2,
                                             win.origin_px[1] + r + tp0 / 2, 0))
        if best is None or cand[0] > best[0]:
            best = cand
    print(f"[4] z=0 确认 用时 {time.perf_counter()-t0:.1f}s → conf={best[0]:.3f} @ ({best[1][0]:.0f},{best[1][1]:.0f})")
    print(f"总耗时 {time.perf_counter()-t_all:.1f}s")
    tiles.close()
    ref.close()


if __name__ == "__main__":
    main()
