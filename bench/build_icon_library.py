"""从真机小地图采集 UI 图标 → 归一化裁切 → 位移容忍去重 → 图标库 + 拼版图。

用户思路：小地图 UI 是固定形状（指北针、传送点、玩家箭头、地标图标十来种），
做成模板库后用模板匹配去掉，比按颜色猜稳定。

输出：var/ui-icons/<idx>.png、library.png（拼版）、arrow_rXXX.png（箭头旋转集）
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.locate import engine as E
from gipos.locate.rotation import rotate_image
from gipos.profile import mask as M
from gipos.profile.store import load_profile

SIZE = 48
MARGIN = 6
MERGE_NCC = 0.90


def gray_of(rgb: np.ndarray) -> np.ndarray:
    return rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114


def candidates(rgb: np.ndarray):
    arr = rgb.astype(np.int16)
    mx = arr.max(axis=2)
    sat = mx - arr.min(axis=2)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    strong = (mx >= 235) | (mx <= 60) | ((r <= 90) & (g >= 172) & (b >= 172)) | ((r >= 150) & (r - g >= 80) & (r - b >= 60))
    for area, y0, y1, x0, x1 in M._components(strong):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if not (12 <= bh <= 56 and 12 <= bw <= 56) or area < 40:
            continue
        yield y0, y1, x0, x1


def norm_patch(gray: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray | None:
    h, w = gray.shape
    yy0, yy1 = max(0, y0 - MARGIN), min(h, y1 + MARGIN)
    xx0, xx1 = max(0, x0 - MARGIN), min(w, x1 + MARGIN)
    if yy1 - yy0 < 8 or xx1 - xx0 < 8:
        return None
    crop = gray[yy0:yy1, xx0:xx1].astype(np.float32)
    p = E.resize_for_match(crop, SIZE, SIZE)
    return (p - p.mean()) / (p.std() + 1e-6)


def best_shift_ncc(a: np.ndarray, b: np.ndarray, pad: int = 3) -> float:
    best = -1.0
    for dy in range(-pad, pad + 1, 2):
        for dx in range(-pad, pad + 1, 2):
            bb = np.roll(np.roll(b, dy, axis=0), dx, axis=1)
            v = float((a * bb).mean())
            best = max(best, v)
    return best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--profile", default="var/profiles/2560x1440-borderless.json")
    ap.add_argument("--out", default="var/ui-icons")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()

    prof = load_profile(args.profile)
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    clusters: list[dict] = []
    arrows: list[np.ndarray] = []
    for _ in range(args.frames):
        rgb = next(cap.frames()).image
        gray = gray_of(rgb)
        for y0, y1, x0, x1 in candidates(rgb):
            p = norm_patch(gray, y0, y1, x0, x1)
            if p is None:
                continue
            for c in clusters:
                if best_shift_ncc(c["patch"], p) >= MERGE_NCC:
                    c["hits"] += 1
                    break
            else:
                clusters.append({"patch": p, "hits": 1, "box": (y0, y1, x0, x1), "gray": gray})
        # 玩家箭头：中心附近最大的青色块
        arr = rgb.astype(np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        cyan = (r <= 90) & (g >= 172) & (b >= 172)
        h, w = cyan.shape
        yy, xx = np.mgrid[0:h, 0:w]
        near_center = np.hypot(yy - h / 2, xx - w / 2) < 0.25 * min(h, w)
        comps = [c for c in M._components(cyan & near_center) if c[0] > 200]
        if comps:
            area, ay0, ay1, ax0, ax1 = max(comps)
            arrows.append(gray[ay0 - 4 : ay1 + 5, ax0 - 4 : ax1 + 5].copy())
    cap.close()

    def safe_crop(gray: np.ndarray, y0: int, y1: int, x0: int, x1: int, m: int = 4) -> np.ndarray:
        h, w = gray.shape
        return gray[max(0, y0 - m) : min(h, y1 + m + 1), max(0, x0 - m) : min(w, x1 + m + 1)]

    clusters.sort(key=lambda c: -c["hits"])
    for i, c in enumerate(clusters):
        raw = safe_crop(c["gray"], *c["box"])
        scaled = E.resize_for_match(raw.astype(np.float32), 96, 96)
        u = np.clip((scaled - scaled.min()) / (scaled.max() - scaled.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
        write_png(out / f"icon_{i:02d}.png", np.dstack([u, u, u]))

    # 箭头旋转集
    if arrows:
        base = arrows[0]
        for angle in range(0, 360, 30):
            rot = base if angle == 0 else rotate_image(base, angle)
            u = np.clip((rot - rot.min()) / (rot.max() - rot.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
            big = np.repeat(np.repeat(u, 2, 0), 2, 1)
            write_png(out / f"arrow_r{angle:03d}.png", np.dstack([big, big, big]))

    cols = 6
    cell = SIZE * 2 + 8
    rows = max(1, (len(clusters) + cols - 1) // cols)
    sheet = np.full((rows * cell + 4, cols * cell + 4, 3), 255, np.uint8)
    for i, c in enumerate(clusters):
        raw = safe_crop(c["gray"], *c["box"])
        scaled = E.resize_for_match(raw.astype(np.float32), 96, 96)
        u = np.clip((scaled - scaled.min()) / (scaled.max() - scaled.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
        r0 = (i // cols) * cell + 4
        c0 = (i % cols) * cell + 4
        sheet[r0 : r0 + u.shape[0], c0 : c0 + u.shape[1]] = np.dstack([u, u, u])
    write_png(out / "library.png", sheet)
    print(f"图标库 {len(clusters)} 个 → {out}/library.png；箭头旋转 {len(list(out.glob('arrow_r*.png')))} 张")
    for i, c in enumerate(clusters[:24]):
        print(f"  #{i:02d} 命中 {c['hits']} 次  bbox={c['box'][1]-c['box'][0]+1}x{c['box'][3]-c['box'][2]+1}")


if __name__ == "__main__":
    main()
