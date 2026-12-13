"""原型：用图标库做形状 NCC 匹配去 UI（对比"只颜色"与"模板+颜色"）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.locate import engine as E
from gipos.maps.match import ncc_map, peak
from gipos.maps.tiles import decode_image
from gipos.profile import mask as M
from gipos.profile.store import load_profile

LIB = Path("assets/ui-icons")
THRESH = 0.90
NMS_PX = 20


def load_library() -> list[tuple[str, np.ndarray, np.ndarray]]:
    order = json.loads((LIB / "library.json").read_text(encoding="utf-8"))["templates"]
    out = []
    for nm in order:
        g = decode_image((LIB / f"{nm}.png").read_bytes())[:, :, 0].astype(np.float32)
        mp = LIB / f"{nm}.mask.png"
        if mp.exists():
            m = decode_image(mp.read_bytes())[:, :, 0] > 127
        else:
            m = np.ones_like(g, dtype=bool)
        out.append((nm, g, m))
    return out


def match(gray: np.ndarray, lib) -> list[tuple[float, int, int, str, np.ndarray]]:
    hits = []
    for nm, tpl, tm in lib:
        if tpl.shape[0] > gray.shape[0] or tpl.shape[1] > gray.shape[1]:
            continue
        score, _ = ncc_map(gray, tpl, mask=tm.astype(np.float32), min_std=1.0)
        v, (r, c) = peak(score)
        if v >= THRESH:
            hits.append((float(v), int(r), int(c), nm, tm))
    hits.sort(reverse=True)
    kept = []
    for v, r, c, nm, tm in hits:
        if any(abs(r - r2) < NMS_PX and abs(c - c2) < NMS_PX for _v2, r2, c2, _n2, _t2 in kept):
            continue
        kept.append((v, r, c, nm, tm))
    return kept


def main() -> None:
    prof = load_profile("var/profiles/2560x1440-borderless.json")
    cap = X11Provider(window_hint_regex="(?i)(yuan|genshin|steam_app)", window_title_regex="", fps=10.0)
    cap.open(prof)
    rgb = next(cap.frames()).image
    cap.close()
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    lib = load_library()
    kept = match(gray, lib)
    print(f"命中 {len(kept)} 个：")
    for v, r, c, nm, _tm in kept:
        print(f"  {nm:12s} conf={v:.3f} @ ({r},{c})")

    stamped = np.zeros(gray.shape, bool)
    h, w = gray.shape
    for _v, r, c, _nm, tm in kept:
        shape = tm.shape
        y0, x0 = r, c
        y1, x1 = min(h, y0 + shape[0]), min(w, x0 + shape[1])
        stamped[y0:y1, x0:x1] |= tm[: y1 - y0, : x1 - x0]

    color_valid = M.ui_mask(rgb)
    # 命中图标的位置：用模板形状**替换**颜色掩膜（轮廓干净、不残留毛边）
    final_valid = color_valid.copy()
    for _v, r, c, _nm, tm in kept:
        shape = tm.shape
        y0, x0 = r, c
        y1, x1 = min(h, y0 + shape[0]), min(w, x0 + shape[1])
        patch_mask = tm[: y1 - y0, : x1 - x0] > 0
        final_valid[y0:y1, x0:x1] = ~patch_mask

    def overlay(valid):
        out = rgb.astype(float).copy()
        out[~valid] = out[~valid] * 0.25 + np.array([255, 0, 0]) * 0.75
        return np.clip(out, 0, 255).astype(np.uint8)
    gap = np.full((h, 10, 3), 255, np.uint8)
    combo = np.concatenate([rgb.astype(np.uint8), gap, overlay(color_valid), gap, overlay(final_valid)], axis=1)
    write_png("var/probe/proto_template_mask.png", np.repeat(np.repeat(combo, 2, 0), 2, 1))
    print(f"颜色掩膜有效 {color_valid.mean():.2f} → 模板+颜色 {final_valid.mean():.2f}")


if __name__ == "__main__":
    main()
