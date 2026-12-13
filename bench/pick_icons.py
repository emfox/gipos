"""从当前小地图帧里挑出"像图标"的候选，拼成带编号的候选表，供人工确认命名。"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.locate import engine as E
from gipos.profile import mask as M
from gipos.profile.store import load_profile


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="var/profiles/2560x1440-borderless.json")
    ap.add_argument("--out", default="var/ui-candidates")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.png"):
        f.unlink()

    prof = load_profile(args.profile)
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    arr = rgb.astype(np.int16)
    mx = arr.max(axis=2); sat = mx - arr.min(axis=2)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    strong = (mx >= 235) | (mx <= 60) | ((r <= 90) & (g >= 172) & (b >= 172)) | ((r >= 150) & (r - g >= 80) & (r - b >= 60))

    picked = []
    for area, y0, y1, x0, x1 in M._components(strong):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if not (13 <= bh <= 50 and 13 <= bw <= 50):
            continue
        if area < 45:
            continue
        ratio = bw / float(bh)
        if not (0.5 <= ratio <= 2.0):
            continue
        y0c, y1c = max(0, y0 - 4), min(gray.shape[0], y1 + 5)
        x0c, x1c = max(0, x0 - 4), min(gray.shape[1], x1 + 5)
        patch = gray[y0c:y1c, x0c:x1c]
        if patch.size == 0 or patch.min() > 70 or patch.max() < 190:
            continue   # 必须有"黑边 + 白底"的对比
        picked.append((area, y0c, y1c, x0c, x1c, patch))

    picked.sort(key=lambda t: -t[0])
    cols, cell = 5, 108
    rows = max(1, (len(picked) + cols - 1) // cols)
    sheet = np.full((rows * cell + 8, cols * cell + 8, 3), 255, np.uint8)
    for i, (area, y0c, y1c, x0c, x1c, patch) in enumerate(picked[:20]):
        scaled = E.resize_for_match(patch.astype(np.float32), 96, 96)
        u = np.clip((scaled - scaled.min()) / (scaled.max() - scaled.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
        write_png(out / f"cand_{i:02d}.png", np.dstack([u, u, u]))
        r0, c0 = (i // cols) * cell + 6, (i % cols) * cell + 6
        sheet[r0 : r0 + 96, c0 : c0 + 96] = np.dstack([u, u, u])
        sheet[r0 : r0 + 3, c0 : c0 + 96] = (200, 0, 0)
    write_png(out / "candidates.png", sheet)
    print(f"候选 {len(picked)} 个（前 20 已画进 candidates.png），按面积降序：")
    for i, (area, y0c, y1c, x0c, x1c, _p) in enumerate(picked[:20]):
        print(f"  #{i:02d} area={area:5d} bbox={y1c-y0c-8}x{x1c-x0c-8} at y={y0c+4} x={x0c+4}")


if __name__ == "__main__":
    main()
