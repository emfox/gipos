"""人工命名的小地图 UI 图标库（紧致裁切 + 形状掩膜）。

每张模板存两份：
  <name>.png        灰度模板（紧贴形状，带 3px 留白，统一 48x48）
  <name>.mask.png   形状掩膜（255=图标像素，0=背景）——匹配时只用形状，去掉背景干扰

产出：assets/ui-icons/{sheet,mask_sheet}.png
"""

from __future__ import annotations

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
PAD = 3


def tight_crop(gray: np.ndarray, mask: np.ndarray, y0: int, y1: int, x0: int, x1: int):
    """按 bbox 裁出图标，缩放到 SIZE，返回 (gray48, mask48)。"""
    h, w = gray.shape
    y0, y1 = max(0, y0 - PAD), min(h, y1 + PAD + 1)
    x0, x1 = max(0, x0 - PAD), min(w, x1 + PAD + 1)
    g = E.resize_for_match(gray[y0:y1, x0:x1].astype(np.float32), SIZE, SIZE)
    m = E.resize_for_match(mask[y0:y1, x0:x1].astype(np.float32), SIZE, SIZE)
    return g, (m > 0.35).astype(np.float32)


def save(name: str, g: np.ndarray, m: np.ndarray | None = None) -> None:
    u = np.clip((g - g.min()) / (g.max() - g.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
    write_png(OUT / f"{name}.png", np.dstack([u, u, u]))
    if m is not None:
        write_png(OUT / f"{name}.mask.png", np.dstack([m * 255, m * 255, m * 255]).astype(np.uint8))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("*.png"):
        f.unlink()
    prof = load_profile("var/profiles/2560x1440-borderless.json")
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    h, w = gray.shape
    arr = rgb.astype(np.int16)
    r_ch, g_ch, b_ch = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mx = arr.max(axis=2)
    sat = mx - arr.min(axis=2)

    names: list[str] = []

    # 1) 玩家箭头：中心区域所有青色像素的整框（不含背景）
    yy, xx = np.mgrid[0:h, 0:w]
    center = np.hypot(yy - h / 2, xx - w / 2) < 0.25 * min(h, w)
    # 箭头是亮青色（R≈76/G≈201/B≈208）；传送点内芯是更深的蓝（G≈150），用 G≥175 分开
    cyan = (r_ch <= 100) & (g_ch >= 175) & (b_ch >= 170) & center
    cc = [c for c in M._components(cyan) if c[0] > 150]
    if cc:
        _a, y0, y1, x0, x1 = max(cc)
        ys, xs = np.array([y0, y1]), np.array([x0, x1])
        g, m = tight_crop(gray, cyan.astype(np.float32), y0, y1, x0, x1)
        for angle in range(0, 360, 30):
            nm = f"arrow_r{angle:03d}"
            if angle == 0:
                save(nm, g, m)
            else:
                save(nm, rotate_image(g, angle), rotate_image(m, angle))
            names.append(nm)

    # 2) 传送锚点：箭头右侧最近的白色菱形
    whiteish = ((mx >= 230) & (sat <= 35)).astype(np.float32)
    if cyan.any():
        ay, ax = float(np.mean(ys)), float(np.mean(xs))
        best = None
        for area, y0, y1, x0, x1 in M._components(whiteish > 0):
            bh, bw = y1 - y0 + 1, x1 - x0 + 1
            if not (14 <= bh <= 40 and 12 <= bw <= 40) or area < 70:
                continue
            cy, cx = (y0 + y1) / 2, (x0 + x1) / 2
            if abs(cy - ay) < 26 and 16 < cx - ax < 70:
                best = (y0, y1, x0, x1)
                break
        if best:
            g, m = tight_crop(gray, whiteish, *best)
            save("waypoint", g, m)
            names.append("waypoint")

    # 3) 指北针 N：顶部固定位置，取一个 36x36 的框
    cy, cx = int(0.095 * h), int(0.475 * w)
    r = 18
    g, m = tight_crop(gray, np.ones_like(gray), cy - r, cy + r, cx - r, cx + r)
    save("compass_n", g)
    names.append("compass_n")

    # 4) 右下角地标图标：白底黑边、尺寸 14~40、面积 ≥70
    icons = 0
    for area, y0, y1, x0, x1 in sorted(M._components((mx >= 235) | (mx <= 60)), key=lambda c: -c[0]):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if not (14 <= bh <= 40 and 12 <= bw <= 40) or area < 70:
            continue
        cy, cx = (y0 + y1) / 2, (x0 + x1) / 2
        if cy < 0.58 * h or cx < 0.55 * w:
            continue
        if cyan.any() and np.hypot(cy - float(np.mean(np.where(cyan)[0])), cx - float(np.mean(np.where(cyan)[1]))) < 40:
            continue
        patch_g = gray[max(0, y0 - 2) : y1 + 3, max(0, x0 - 2) : x1 + 3]
        if patch_g.size == 0 or patch_g.max() < 200 or patch_g.min() > 70:
            continue   # 没有"白底+黑边"的对比，多半是阴影/地图碎片
        ui = ((mx >= 235) | (mx <= 60)).astype(np.float32)
        g, m = tight_crop(gray, ui, y0, y1, x0, x1)
        save(f"icon_{icons}", g, m)
        names.append(f"icon_{icons}")
        icons += 1
        if icons >= 6:
            break

    # 拼版：模板 / 掩膜 两行
    files = sorted([n for n in names])
    from gipos.maps.tiles import decode_image

    def make_sheet(suffix: str, fname: str) -> None:
        cols, cell = 6, 108
        rows = max(1, (len(files) + cols - 1) // cols)
        sheet = np.full((rows * cell + 8, cols * cell + 8, 3), 255, np.uint8)
        for i, nm in enumerate(files):
            p = OUT / f"{nm}{suffix}.png"
            if not p.exists():
                continue
            u = decode_image(p.read_bytes())
            u = u[:, :, 0] if u.ndim == 3 else u
            r0, c0 = (i // cols) * cell + 6, (i % cols) * cell + 6
            sheet[r0 : r0 + u.shape[0], c0 : c0 + u.shape[1]] = np.dstack([u, u, u])
            sheet[r0 : r0 + 3, c0 : c0 + u.shape[1]] = (200, 0, 0)
        write_png(OUT / fname, sheet)

    make_sheet("", "sheet.png")
    make_sheet(".mask", "mask_sheet.png")
    print(f"入库 {len(files)} 个 → {OUT}/sheet.png（上排模板，下排形状掩膜）")
    for i, nm in enumerate(files):
        print(f"  #{i:02d} {nm}")


if __name__ == "__main__":
    main()
