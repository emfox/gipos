"""按单个图标重建库：拆开成对的模板，掩膜优先用 wiki 图标的 alpha（形状精确）。

流程：真机帧 → ui_mask 的连通块 → 每个块单独裁 48×48（不缩放）→
      与 wiki 图标按 bbox 高度缩放做 IoU 匹配（≥0.6 才采用）→
      掩膜 = wiki alpha；否则退回颜色掩膜填洞。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.locate import engine as E
from gipos.maps.tiles import decode_image
from gipos.profile import mask as M
from gipos.profile.store import load_profile

LIB = Path("assets/ui-icons")
WIKI = Path("var/wiki-icons")
SIZE = 48


def wiki_icons():
    out = []
    for p in sorted(WIKI.glob("*.png")):
        if p.stem == "types":
            continue
        try:
            a = np.array(Image.open(p).convert("RGBA"))
        except Exception:
            continue
        alpha = a[:, :, 3] > 40
        ys, xs = np.where(alpha)
        if len(ys) < 40:
            continue
        out.append((p.stem, alpha[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]))
    return out


def scaled_alpha(alpha: np.ndarray, h: int):
    w = max(4, int(round(alpha.shape[1] * h / alpha.shape[0])))
    if h > SIZE or w > SIZE:
        return None
    small = E.resize_for_match(alpha.astype(np.float32), h, w) > 0.5
    out = np.zeros((SIZE, SIZE), bool)
    yb = (SIZE - h) // 2
    xb = (SIZE - w) // 2
    out[yb : yb + h, xb : xb + w] = small
    return out


def main() -> None:
    prof = load_profile("var/profiles/2560x1440-borderless.json")
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    ui = (~M.ui_mask(rgb)).astype(np.float32)
    wiki = wiki_icons()
    print("wiki 图标", len(wiki))

    comps = []
    for c in M._components(ui > 0):
        area, y0, y1, x0, x1 = c
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if area < 60 or not (10 <= bh <= 50 and 10 <= bw <= 50):
            continue
        if bh * bw > 2500:
            continue
        comps.append(c)
    comps.sort(key=lambda c: -c[0])
    print("候选单图标", len(comps))

    for old in LIB.glob("tpl_*.png"):
        old.unlink()
    d = json.loads((LIB / "library.json").read_text(encoding="utf-8"))
    d["templates"] = [t for t in d["templates"] if not t.startswith("tpl_")]

    added = []
    for idx, (area, y0, y1, x0, x1) in enumerate(comps[:10]):
        cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
        r = SIZE // 2
        yb, xb = max(0, cy - r), max(0, cx - r)
        patch = gray[yb : yb + SIZE, xb : xb + SIZE]
        if patch.shape != (SIZE, SIZE):
            continue
        base = np.zeros((SIZE, SIZE), bool)
        sub = ui[y0 : y1 + 1, x0 : x1 + 1] > 0
        base[y0 - yb : y0 - yb + sub.shape[0], x0 - xb : x0 - xb + sub.shape[1]] = sub
        base = M._close(base, 1)
        ys2, xs2 = np.where(base)
        h = ys2.max() - ys2.min() + 1

        best = None
        for name, alpha in wiki:
            cand = scaled_alpha(alpha, h)
            if cand is None:
                continue
            shift_y = (ys2.min() + ys2.max()) // 2 - SIZE // 2
            shift_x = (xs2.min() + xs2.max()) // 2 - SIZE // 2
            cand_s = np.roll(np.roll(cand, shift_y, axis=0), shift_x, axis=1)
            inter = float((cand_s & base).sum())
            union = float((cand_s | base).sum())
            if union < 1:
                continue
            iou = inter / union
            if best is None or iou > best[0]:
                best = (iou, name, cand_s)
        if best and best[0] >= 0.60:
            iou, name, mask = best
            nm = f"tpl_{idx:02d}"
            u = np.clip((patch - patch.min()) / (patch.max() - patch.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
            write_png(LIB / f"{nm}.png", np.stack([u, u, u], axis=2))
            write_png(LIB / f"{nm}.mask.png", np.stack([mask.astype(np.uint8) * 255] * 3, axis=2))
            d["templates"].append(nm)
            added.append((nm, name, iou, area))
    (LIB / "library.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print("入库：")
    for nm, name, iou, area in added:
        print(f"  {nm} ← wiki「{name}」 IoU={iou:.2f} (area {area})")


if __name__ == "__main__":
    main()
