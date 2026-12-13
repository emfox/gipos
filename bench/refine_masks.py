"""按图标类型细化掩膜：轮廓闭合 → 填内部 → 去掉碎块 → 膨胀 1px。

三类规则（按真机观察）：
- 描边型（刀叉、眼睛背包、钻石）：取黑色描边（灰度 ≤90）闭合后填满
- 白底型（传送点）：取亮像素（≥200）
- 灰字型（N）：取比地图更亮的一层灰（≥205）
所有掩膜最后都去掉 <60 像素的碎块。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from gipos.core.png import write_png
from gipos.maps.tiles import decode_image
from gipos.profile import mask as M

LIB = Path("assets/ui-icons")
RULES = {"tpl_02": "bright", "tpl_03": "bright", "compass_n": "gray"}
MIN_AREA = 60


def build_pair(g: np.ndarray) -> np.ndarray:
    """一对图标（刀叉+猫脸）用"闭运算 3 → 填洞 → 腐蚀 2"缝成整体，保证内部无洞。"""
    closed = M._close(g <= 90, 3)
    filled = np.zeros_like(closed)
    for _a, y0, y1, x0, x1 in M._components(closed):
        filled[y0 : y1 + 1, x0 : x1 + 1] |= M._fill_holes(closed[y0 : y1 + 1, x0 : x1 + 1])
    return M._dilate(M._erode(filled, 2), 1)


def build(nm: str) -> np.ndarray:
    g = decode_image((LIB / f"{nm}.png").read_bytes())[:, :, 0].astype(np.float32)
    if nm == "tpl_00":
        return build_pair(g)
    kind = RULES.get(nm, "outline")
    if kind == "outline":
        base = g <= 90
        base = M._close(base, 1)
    elif kind == "bright":
        base = M._close(g >= 200, 2)
    else:
        base = M._close(g >= 205, 2)
    comps = M._components(base)
    if not comps:
        return base
    # 每个块各自填洞：像"刀叉+猫脸"这种一对图标的模板，两块都要补齐（猫脸中心）
    out = np.zeros_like(base)
    for _a, y0, y1, x0, x1 in comps:
        out[y0 : y1 + 1, x0 : x1 + 1] |= M._fill_holes(base[y0 : y1 + 1, x0 : x1 + 1])
    # 去掉碎块
    keep = np.zeros_like(out)
    for area, ay0, ay1, ax0, ax1 in M._components(out):
        if area >= MIN_AREA:
            keep[ay0 : ay1 + 1, ax0 : ax1 + 1] |= out[ay0 : ay1 + 1, ax0 : ax1 + 1]
    return M._dilate(keep, 1)


def main() -> None:
    order = json.loads((LIB / "library.json").read_text(encoding="utf-8"))["templates"]
    for nm in order:
        m = build(nm)
        write_png(LIB / f"{nm}.mask.png", np.dstack([(m.astype(np.uint8) * 255)] * 3))
        print(f"{nm}: 掩膜占比 {m.mean():.2f}")
    tiles = []
    for nm in order:
        g = decode_image((LIB / f"{nm}.png").read_bytes())[:, :, 0]
        mm = decode_image((LIB / f"{nm}.mask.png").read_bytes())[:, :, 0]
        pair = np.concatenate(
            [np.dstack([g, g, g]), np.full((48, 4, 3), 255, np.uint8), np.dstack([mm, mm, mm])], axis=1
        )
        tiles.append(np.repeat(np.repeat(pair, 3, 0), 3, 1))
    h = max(t.shape[0] for t in tiles)
    ws = sum(t.shape[1] for t in tiles) + 8 * (len(tiles) - 1)
    sheet = np.full((h, ws, 3), 255, np.uint8)
    x = 0
    for t in tiles:
        sheet[: t.shape[0], x : x + t.shape[1]] = t
        x += t.shape[1] + 8
    write_png(LIB / "pairs.png", sheet)


if __name__ == "__main__":
    main()
