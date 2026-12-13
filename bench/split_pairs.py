"""把"一对图标"的模板拆成两个独立模板（各自 48×48 + 形状掩膜）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from gipos.core.png import write_png
from gipos.maps.tiles import decode_image
from gipos.profile import mask as M

LIB = Path("assets/ui-icons")
SIZE = 48


def split(nm: str) -> list[str]:
    g = decode_image((LIB / f"{nm}.png").read_bytes())[:, :, 0].astype(np.float32)
    dark = M._close(g <= 80, 1)
    comps = [c for c in M._components(dark) if c[0] >= 150]
    out = []
    for idx, (area, y0, y1, x0, x1) in enumerate(comps):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if bh > SIZE or bw > SIZE:
            continue
        cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
        r = SIZE // 2
        yb, xb = cy - r, cx - r
        patch = np.zeros((SIZE, SIZE), np.float32)
        mask = np.zeros((SIZE, SIZE), bool)
        sy0, sy1 = max(0, yb), min(g.shape[0], yb + SIZE)
        sx0, sx1 = max(0, xb), min(g.shape[1], xb + SIZE)
        patch[sy0 - yb : sy1 - yb, sx0 - xb : sx1 - xb] = g[sy0:sy1, sx0:sx1]
        sub = M._fill_holes(dark[y0 : y1 + 1, x0 : x1 + 1])
        mask[sy0 - yb : sy0 - yb + sub.shape[0], sx0 - xb : sx0 - xb + sub.shape[1]] = sub
        mask = M._dilate(mask, 1)
        name = f"split_{nm}_{idx}"
        u = np.clip((patch - patch.min()) / (patch.max() - patch.min() + 1e-6) * 255, 0, 255).astype(np.uint8)
        write_png(LIB / f"{name}.png", np.stack([u, u, u], axis=2))
        write_png(LIB / f"{name}.mask.png", np.stack([mask.astype(np.uint8) * 255] * 3, axis=2))
        out.append(name)
    return out


def main() -> None:
    d = json.loads((LIB / "library.json").read_text(encoding="utf-8"))
    names = list(d["templates"])
    for nm in ("tpl_00", "tpl_06"):
        if nm not in names:
            continue
        new = split(nm)
        d["templates"] = [t for t in d["templates"] if t != nm]
        for x in (".png", ".mask.png"):
            (LIB / f"{nm}{x}").unlink(missing_ok=True)
        d["templates"].extend(new)
        print(f"{nm} → {new}")
    (LIB / "library.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print("库:", d["templates"])


if __name__ == "__main__":
    main()
