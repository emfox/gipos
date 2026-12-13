"""用第二版掩膜的输出直接建图标库：掩膜判出来的连通块 = 轮廓完整的图标。

流程：ui_mask(rgb) → ui = 无效像素 → 连通块 → 按尺寸过滤 → 每块存 灰度模板 + 形状掩膜。
玩家箭头（中心附近）额外生成 12 个角度的旋转模板。
输出：assets/ui-icons/{tpl_XX,arrow_rXXX}.png 与 .mask.png、sheet.png、library.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.locate import engine as E
from gipos.locate.rotation import rotate_image
from gipos.profile import mask as M
from gipos.profile.store import load_profile

OUT = Path("assets/ui-icons")
SIZE = 48
PAD = 2


def crop_pair(gray: np.ndarray, mask: np.ndarray, y0: int, y1: int, x0: int, x1: int):
    """以连通块中心裁 **固定 SIZE×SIZE、不缩放** —— 保持图标原始像素尺寸。

    之前缩放到 48×48 会把 30 px 的图标拉大，匹配时对不上（实测最高只有 0.62）。
    """
    h, w = gray.shape
    cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
    r = SIZE // 2
    y0c, y1c = max(0, cy - r), min(h, cy - r + SIZE)
    x0c, x1c = max(0, cx - r), min(w, cx - r + SIZE)
    g = np.zeros((SIZE, SIZE), np.float32)
    m = np.zeros((SIZE, SIZE), np.float32)
    gh, gw = y1c - y0c, x1c - x0c
    g[:gh, :gw] = gray[y0c:y1c, x0c:x1c]
    m[:gh, :gw] = mask[y0c:y1c, x0c:x1c]
    # 只填"窗口中心那个图标"内部的洞（猫脸中央的浅色等按颜色抓不到）；
    # 不能整窗填洞，否则相邻图标之间的空隙会被连成一团
    base = M._close(m > 0.4, 1)   # 封住 1px 的描边缺口（猫脸这种），不至于粘连相邻图标
    out = base.copy()
    # 对每个"图标尺寸"的连通块各自填洞（猫脸中心、背包的白色十字等按颜色抓不到）；
    # 不整窗填洞，否则相邻图标之间的空隙会被连成一团（真机反馈）
    for _a, y0b, y1b, x0b, x1b in M._components(base):
        bh, bw = y1b - y0b + 1, x1b - x0b + 1
        if bh > 42 or bw > 42:
            continue
        out[y0b : y1b + 1, x0b : x1b + 1] = M._fill_holes(base[y0b : y1b + 1, x0b : x1b + 1])
    out = M._dilate(out, 1)
    return g, out.astype(np.float32)


def save(name: str, g: np.ndarray, m: np.ndarray) -> None:
    u = np.clip((g - g.min()) / (g.max() - g.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
    write_png(OUT / f"{name}.png", np.dstack([u, u, u]))
    write_png(OUT / f"{name}.mask.png", np.dstack([m * 255] * 3).astype(np.uint8))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--merge", action="store_true", help="并入已有库（默认重建）")
    ap.add_argument("--no-arrows", action="store_true", help="不生成箭头旋转模板（箭头改由区域生长处理）")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    existing: list[str] = []
    if args.merge and (OUT / "library.json").exists():
        existing = json.loads((OUT / "library.json").read_text(encoding="utf-8")).get("templates", [])
    else:
        for f in OUT.glob("*.png"):
            f.unlink()
    prof = load_profile("var/profiles/2560x1440-borderless.json")
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()

    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    h, w = gray.shape
    valid = M.ui_mask(rgb)
    ui = (~valid).astype(np.float32)
    ui[: int(0.03 * h), :] = 0     # 顶部 UI 条带不要
    arr = rgb.astype(np.int16)
    mx = arr.max(axis=2)
    bright_px = mx >= 230
    dark_px = mx <= 60
    comps = []
    for area, y0, y1, x0, x1 in M._components(ui > 0):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if area < 50 or bh < 12 or bw < 10 or bh > 110 or bw > 110:
            continue
        if bh * bw > 9000:          # 整圈边框/暗角那一大块
            continue
        sub = ui[y0 : y1 + 1, x0 : x1 + 1] > 0
        fill = area / float(bh * bw)
        b = float(bright_px[y0 : y1 + 1, x0 : x1 + 1][sub].mean()) if sub.any() else 0.0
        d = float(dark_px[y0 : y1 + 1, x0 : x1 + 1][sub].mean()) if sub.any() else 0.0
        # 道路/阴影是细长低填充、且几乎没有白底；图标填充高且带白底或黑边
        if fill < 0.40 or (b < 0.12 and d < 0.08):
            continue
        comps.append((area, y0, y1, x0, x1))
    comps.sort(key=lambda c: -c[0])

    def load_mask(nm: str) -> np.ndarray | None:
        from gipos.maps.tiles import decode_image
        p = OUT / f"{nm}.mask.png"
        if not p.exists():
            return None
        u = decode_image(p.read_bytes())[:, :, 0]
        return (u > 127).astype(np.float32)

    existing_masks = {nm: m for nm in existing if (m := load_mask(nm)) is not None}

    names: list[str] = []
    arrow_comp = None
    ay = ax = 0.0
    for area, y0, y1, x0, x1 in comps:
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if not (10 <= bh <= 70 and 10 <= bw <= 70):
            continue
        cy, cx = (y0 + y1) / 2, (x0 + x1) / 2
        if abs(cy - h / 2) < 18 and abs(cx - w / 2) < 30 and arrow_comp is None:
            arrow_comp = (y0, y1, x0, x1)
            ay, ax = cy, cx
            continue
        g, m = crop_pair(gray, ui, y0, y1, x0, x1)
        # 形状去重：和库里已有模板 IoU 高就跳过（同一图标不同位置/帧）
        dup = False
        for em in existing_masks.values():
            inter = float((m * em).sum())
            union = float(((m + em) > 0).sum())
            if union > 0 and inter / union >= 0.80:
                dup = True
                break
        if dup:
            continue
        idx = len(existing) + len(names)
        nm = f"tpl_{idx:02d}"
        save(nm, g, m)
        names.append(nm)

    if arrow_comp is not None and not args.no_arrows:
        g, m = crop_pair(gray, ui, *arrow_comp)
        for angle in range(0, 360, 30):
            nm = f"arrow_r{angle:03d}"
            if angle == 0:
                save(nm, g, m)
            else:
                save(nm, rotate_image(g, angle), rotate_image(m, angle))
            names.insert(0, nm)

    # 拼版
    order = [n for n in names]
    cols, cell = 6, 108
    rows = max(1, (len(order) + cols - 1) // cols)
    sheet = np.full((rows * cell + 8, cols * cell + 8, 3), 255, np.uint8)
    from gipos.maps.tiles import decode_image

    for i, nm in enumerate(order):
        p = OUT / f"{nm}.png"
        u = decode_image(p.read_bytes())[:, :, 0]
        u = np.repeat(np.repeat(u, 2, 0), 2, 1)
        r0, c0 = (i // cols) * cell + 6, (i % cols) * cell + 6
        sheet[r0 : r0 + u.shape[0], c0 : c0 + u.shape[1]] = np.dstack([u, u, u])
        sheet[r0 : r0 + 3, c0 : c0 + u.shape[1]] = (200, 0, 0)
    write_png(OUT / "sheet.png", sheet)

    masks = np.full((rows * cell + 8, cols * cell + 8, 3), 255, np.uint8)
    for i, nm in enumerate(order):
        p = OUT / f"{nm}.mask.png"
        u = decode_image(p.read_bytes())[:, :, 0]
        u = np.repeat(np.repeat(u, 2, 0), 2, 1)
        r0, c0 = (i // cols) * cell + 6, (i % cols) * cell + 6
        masks[r0 : r0 + u.shape[0], c0 : c0 + u.shape[1]] = np.dstack([u, u, u])
        masks[r0 : r0 + 3, c0 : c0 + u.shape[1]] = (200, 0, 0)
    write_png(OUT / "masks.png", masks)

    (OUT / "library.json").write_text(
        json.dumps({"size": SIZE, "templates": order}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"入库 {len(order)} 个：")
    for i, nm in enumerate(order):
        print(f"  {i:02d} {nm}")


if __name__ == "__main__":
    main()
