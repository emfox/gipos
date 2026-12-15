"""几何掩膜：中心箭头、外环与任务环都不参与匹配。规则见 docs/capture.md §6。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..core.errors import MapError
from ..core.png import write_png


def geometric_mask(
    width: int,
    height: int,
    usable_ring: tuple[float, float] = (0.20, 0.85),
    quest_ring: tuple[float, float] = (0.62, 0.72),
    cave: bool = False,
) -> np.ndarray:
    """返回 HxW uint8（255 = 参与匹配，0 = 排除）。"""
    if width <= 0 or height <= 0:
        raise ValueError("mask size must be positive")
    lo, hi = usable_ring
    if cave:
        lo, hi = max(lo, 0.25), min(hi, 0.80)
    yy, xx = np.mgrid[0:height, 0:width]
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    radius = min(width, height) / 2.0
    r = np.hypot(xx - cx, yy - cy) / radius
    keep = (r >= lo) & (r <= hi)
    if quest_ring is not None:
        q0, q1 = quest_ring
        keep &= ~((r > q0) & (r < q1))
    return (keep * 255).astype(np.uint8)


def coverage(mask: np.ndarray) -> float:
    """参与匹配的像素占比（掩膜为 0 的比例）。"""
    total = mask.size
    if total == 0:
        return 1.0
    return float((mask == 0).sum()) / total


def save_mask(mask: np.ndarray, path: str | Path) -> None:
    write_png(path, np.repeat(mask[:, :, None], 3, axis=2))


def load_mask(path: str | Path) -> np.ndarray:
    from ..core.png import read_png

    rgb = read_png(path)
    gray = rgb[:, :, 0]
    return np.where(gray > 127, 255, 0).astype(np.uint8)


def adaptive_mask(gray: np.ndarray, base: np.ndarray | None = None, *, sat: float = 55.0, bright: float = 235.0) -> np.ndarray:
    """在小地图上再挖掉"图标/文字"：高饱和像素（任务图标、传送点）与近白像素（文字、指北针）。

    真实数据教训：蒙德城小地图上有 `N`、三个 `!`、一排白色图标和底部地名文字，
    这些不是地图内容，参与 NCC 会把相关性压到 0.2 左右。
    灰度图无法直接判饱和，所以这里按"灰度值异常高"（近白）和局部高对比做近似；
    有彩色帧时应传 RGB（见 mask_from_rgb）。
    """
    valid = np.asarray(base, dtype=bool) if base is not None else np.ones(gray.shape, dtype=bool)
    g = np.asarray(gray, dtype=np.float32)
    valid &= g < bright
    return valid


def mask_from_rgb(rgb: np.ndarray, base: np.ndarray | None = None, *, sat: float = 150.0, bright: float = 250.0) -> np.ndarray:
    """彩色版：只挖"真正的 UI"——高饱和图标（红 `!`、青色箭头）与近白文字/图标底。

    实测阈值：sat>55 会把红色屋顶也挖掉（蒙德城有效像素只剩 26%、conf 0.62）；
    放到 sat>150 / bright>=250 后保留屋顶、只去 UI，有效 53%、conf **0.766**。
    再加宽外环会掉到 0.53（外圈是暗角 + 一排 HUD 图标），所以环保持 0.20–0.85。
    """
    arr = np.asarray(rgb, dtype=np.int16)
    valid = np.asarray(base, dtype=bool) if base is not None else np.ones(arr.shape[:2], dtype=bool)
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    valid &= (mx - mn) < sat
    valid &= mx < bright
    return valid


def _dilate(mask: np.ndarray, px: int) -> np.ndarray:
    """方形膨胀（不依赖 scipy）：把 UI 图标连同描边一起吃掉。"""
    m = np.asarray(mask, dtype=bool)
    for _ in range(max(0, int(px))):
        m = (
            m
            | np.pad(m[1:, :], ((0, 1), (0, 0)))
            | np.pad(m[:-1, :], ((1, 0), (0, 0)))
            | np.pad(m[:, 1:], ((0, 0), (0, 1)))
            | np.pad(m[:, :-1], ((0, 0), (1, 0)))
        )
    return m


def _components(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """4 邻域连通块：返回 [(area, y0, y1, x0, x1), ...]。用栈式 flood fill，不依赖 scipy。"""
    m = np.asarray(mask, dtype=bool)
    h, w = m.shape
    seen = np.zeros_like(m)
    out: list[tuple[int, int, int, int, int]] = []
    for sy in range(h):
        for sx in range(w):
            if not m[sy, sx] or seen[sy, sx]:
                continue
            stack = [(sy, sx)]
            seen[sy, sx] = True
            area = 0
            y0 = y1 = sy
            x0 = x1 = sx
            while stack:
                y, x = stack.pop()
                area += 1
                y0, y1 = min(y0, y), max(y1, y)
                x0, x1 = min(x0, x), max(x1, x)
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
            out.append((area, y0, y1, x0, x1))
    return out


def _fill_holes(block: np.ndarray) -> np.ndarray:
    """把一个连通块内部的"洞"填上，但**保持原有外形**（不做矩形化）。

    图标/传送点的内部细节（传送点中间的蓝、图标里的灰）是因为按颜色抓不到才漏的，
    它们四周被 UI 像素包围 → 用"从边框泛洪，没被泛到的非 UI 像素就是洞"来填。
    """
    b = np.asarray(block, dtype=bool)
    h, w = b.shape
    pad = np.pad(b, 1, constant_values=False)
    outside = np.zeros_like(pad)
    stack = [(0, 0)]
    outside[0, 0] = True
    while stack:
        y, x = stack.pop()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < pad.shape[0] and 0 <= nx < pad.shape[1] and not pad[ny, nx] and not outside[ny, nx]:
                outside[ny, nx] = True
                stack.append((ny, nx))
    holes = (~pad) & (~outside)
    return b | holes[1:-1, 1:-1]


def _clean_ui(ui: np.ndarray, *, min_speck: int = 25, icon_min: int = 35, icon_max: int = 90) -> np.ndarray:
    """清掉随机碎点，并把"图标类"连通块整块填成矩形。

    真机反馈：
    - 传送点中间是蓝色、图标内部有细节，按颜色挖不干净 → 对 compact 的块直接填 bbox
    - 顶部/底部会冒出 1–3 个随机像素被误判 → 面积 < min_speck 的块直接丢弃
    """
    ui = np.asarray(ui, dtype=bool)
    h, w = ui.shape
    cleaned = np.zeros_like(ui)
    for area, y0, y1, x0, x1 in _components(ui):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        # 随机碎点：又小又方（≤3×3 且面积 < 12）→ 丢弃（真机上顶部/底部会冒 1–3 个）
        if area < 12 and bh <= 3 and bw <= 3:
            continue
        # 保留原轮廓，只补内部空洞（不要把图标变成方块——用户明确反馈过）
        sub = ui[y0 : y1 + 1, x0 : x1 + 1]
        cleaned[y0 : y1 + 1, x0 : x1 + 1] |= _fill_holes(sub)
    return cleaned


def ui_mask(rgb: np.ndarray, *, radius: float = 0.985, dilate_px: int = 3) -> np.ndarray:
    """小地图专用掩膜（第二版，真机确认"大方向正确"的那版）。

    - 整圆保留，不在 0.85R 处挖环
    - 中心只挖**蓝色三角形玩家箭头**（按颜色，不用大圆）
    - 图标按"近黑 / 近白 / 高饱和"检测后膨胀，描边一起吃掉
    - 不做矩形化、不做填洞（那两版用户否决）

    返回 bool：True = 有效（参与匹配）。
    """
    arr = np.asarray(rgb, dtype=np.int16)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise MapError("ui_mask needs an RGB frame")
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    rr = np.hypot(yy - cy, xx - cx) / (min(h, w) / 2.0)
    valid = rr <= radius

    r_ch, g_ch, b_ch = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    sat = mx - mn

    near_white = (mx >= 235) & (sat <= 25)          # 白框、白字、指北针
    near_black = mx <= 50                            # 图标黑实体、描边
    # 箭头是亮青色三角（R≈46/G≈209/B≈226）；青色建筑 R≈104/G≈162/B≈167，不会误伤
    cyan_arrow = (r_ch <= 90) & (g_ch >= 172) & (b_ch >= 172)
    red_marker = (r_ch >= 150) & (r_ch - g_ch >= 80) & (r_ch - b_ch >= 60)
    ui = near_white | near_black | cyan_arrow | red_marker
    return valid & ~_dilate(ui, dilate_px)


def arrow_mask(rgb: np.ndarray, *, tolerance: int = 90, center_offset: int = 0) -> np.ndarray:
    """从**圆心**做区域生长抓玩家箭头（位置固定、颜色固定，只是角度不同）。

    实测：中心颜色约 (0,207,255)；青色建筑 (104,162,167) 会被 R≤75 排掉，
    传送点内芯深蓝 (60,120,200) 会被 G≥170 排掉。生长结果就是箭头形状本身。
    """
    arr = np.asarray(rgb, dtype=np.int16)
    h, w = arr.shape[:2]
    cy, cx = h // 2 + center_offset, w // 2
    ref = arr[cy, cx].astype(np.int32)

    def similar(p: np.ndarray) -> bool:
        return int(np.abs(p - ref).sum()) < tolerance and p[0] <= 75 and p[1] >= 170 and p[2] >= 190

    seen = np.zeros((h, w), dtype=bool)
    out = np.zeros((h, w), dtype=bool)
    if not similar(arr[cy, cx]):
        return out
    stack = [(cy, cx)]
    seen[cy, cx] = True
    while stack:
        y, x = stack.pop()
        out[y, x] = True
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < h and 0 <= nx < w and not seen[ny, nx] and similar(arr[ny, nx]):
                seen[ny, nx] = True
                stack.append((ny, nx))
    if not out.any():
        return out
    # 箭头左半部分是高光（近白），颜色生长会停在边界：在生长结果的 bbox 内，
    # 把紧邻生长区的亮像素也并进来（只在这个小框里，不会吃到道路）
    ys, xs = np.where(out)
    y0, y1 = max(0, ys.min() - 2), min(h, ys.max() + 3)
    x0, x1 = max(0, xs.min() - 2), min(w, xs.max() + 3)
    bright = (arr.max(axis=2) >= 215)
    grown = _dilate(out, 2)
    return grown & bright | out


def _load_icon_library():
    """读 assets/ui-icons 的图标模板（灰度 48x48 + 形状掩膜）。"""
    import json
    from pathlib import Path

    from ..maps.tiles import decode_image

    root = Path(__file__).resolve().parents[3] / "assets" / "ui-icons"
    manifest = root / "library.json"
    if not manifest.exists():
        return []
    names = json.loads(manifest.read_text(encoding="utf-8")).get("templates", [])
    lib = []
    for nm in names:
        g = root / f"{nm}.png"
        m = root / f"{nm}.mask.png"
        if not g.exists():
            continue
        gray = decode_image(g.read_bytes())[:, :, 0].astype(np.float32)
        mask = decode_image(m.read_bytes())[:, :, 0] > 127 if m.exists() else np.ones(gray.shape, bool)
        lib.append((nm, gray, mask))
    return lib


def match_icons(gray: np.ndarray, lib, *, threshold: float = 0.85, nms_px: int = 20):
    """形状 NCC 找图标，返回 [(conf, row, col, name, template_mask)]。"""
    from ..maps.match import ncc_map, peak

    hits = []
    for nm, tpl, tm in lib:
        if tpl.shape[0] > gray.shape[0] or tpl.shape[1] > gray.shape[1]:
            continue
        score, _ = ncc_map(gray, tpl, mask=tm.astype(np.float32), min_std=1.0)
        value, (r, c) = peak(score)
        if value >= threshold:
            hits.append((float(value), int(r), int(c), nm, tm))
    hits.sort(reverse=True)
    kept = []
    for item in hits:
        _v, r, c, _nm, _tm = item
        if any(abs(r - r2) < nms_px and abs(c - c2) < nms_px for _v2, r2, c2, _n2, _t2 in kept):
            continue
        kept.append(item)
    return kept


def ui_mask_with_library(
    rgb: np.ndarray,
    *,
    radius: float = 0.88,
    dilate_px: int = 2,
    compass_box: tuple[float, float, float, float] = (0.42, 0.53, 0.06, 0.15),
):
    """颜色规则（第二版） + 箭头区域生长 + 图标模板替换。返回 bool（True=有效）。"""
    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    valid = ui_mask(rgb, radius=radius, dilate_px=dilate_px)
    lib = _load_icon_library()
    hits = match_icons(gray, lib) if lib else []
    h, w = valid.shape
    for _v, r, c, _nm, tm in hits:
        y0, x0 = r, c
        y1, x1 = min(h, y0 + tm.shape[0]), min(w, x0 + tm.shape[1])
        patch = tm[: y1 - y0, : x1 - x0]
        valid[y0:y1, x0:x1] = ~patch

    # 箭头最后处理：图标模板的窗口可能覆盖到箭头，不能让它把箭头重新"变回有效"
    arrow = arrow_mask(rgb)
    if arrow.any():
        valid &= ~_dilate(arrow, 1)
    # 指北针 N：**静态形状掩膜**（assets/ui-icons/compass_n.mask.png，字母轮廓），按固定位置贴
    n_mask = _compass_letter_mask()
    if n_mask is not None:
        # 该模板当年以 ROI 点 (0.103h, 0.519w) 为中心裁的 48×48
        top = int(round(0.103 * h)) - n_mask.shape[0] // 2
        left = int(round(0.519 * w)) - n_mask.shape[1] // 2
        vy0, vx0 = max(0, top), max(0, left)
        vy1, vx1 = min(h, top + n_mask.shape[0]), min(w, left + n_mask.shape[1])
        if vy1 > vy0 and vx1 > vx0:
            sub = n_mask[vy0 - top : vy1 - top, vx0 - left : vx1 - left]
            valid[vy0:vy1, vx0:vx1] &= ~sub
    return valid


def _compass_letter_mask() -> np.ndarray | None:
    """读 assets/ui-icons/compass_n.mask.png（N 的字母形状，固定位置套用）。"""
    from pathlib import Path

    from ..maps.tiles import decode_image

    p = Path(__file__).resolve().parents[3] / "assets" / "ui-icons" / "compass_n.mask.png"
    if not p.exists():
        return None
    m = decode_image(p.read_bytes())[:, :, 0] > 127
    return m if m.any() else None


def _erode(mask: np.ndarray, px: int) -> np.ndarray:
    m = np.asarray(mask, dtype=bool)
    for _ in range(max(0, int(px))):
        m = (
            m
            & np.pad(m[1:, :], ((0, 1), (0, 0)))
            & np.pad(m[:-1, :], ((1, 0), (0, 0)))
            & np.pad(m[:, 1:], ((0, 0), (0, 1)))
            & np.pad(m[:, :-1], ((0, 0), (1, 0)))
        )
    return m


def _close(mask: np.ndarray, px: int) -> np.ndarray:
    """闭运算：先膨胀后腐蚀，封住图标内部与外部连通的开口（猫脸中心那种）。"""
    return _erode(_dilate(mask, px), px)


def _load_wiki_icons():
    """读 assets/wiki-icons 的原始图标（带 alpha）：形状精确，用 alpha 当掩膜。"""
    from pathlib import Path

    from PIL import Image

    root = Path(__file__).resolve().parents[3] / "assets" / "wiki-icons"
    out = []
    if not root.exists():
        return out
    for p in sorted(root.glob("*.png")):
        try:
            a = np.asarray(Image.open(p).convert("RGBA"))
        except Exception:
            continue
        alpha = a[:, :, 3] > 40
        ys, xs = np.where(alpha)
        if len(ys) < 40:
            continue
        g = (a[:, :, :3].astype(np.float32) @ np.array([0.299, 0.587, 0.114])).astype(np.float32)
        out.append((p.stem, g[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1], alpha[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]))
    return out


def wiki_icon_masks_local(
    rgb: np.ndarray, *, min_conf: float = 0.72, pad: int = 24
):
    """只在"疑似图标块"附近用 wiki 原版图标匹配（先按块高度定尺度，再在局部窗口内找）。

    全球多尺度搜索要 1.9 秒（4 图标 × 21 尺度 × 291²），实时用不起；
    局部搜索通常 <50 ms，因为模板只有几十像素、窗口也小。
    """
    from ..maps.imageops import resize_for_match
    from ..maps.match import ncc_map, peak

    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    ui = (~ui_mask(rgb)).astype(np.float32)
    lib = _load_wiki_icons()
    hits = []
    for area, y0, y1, x0, x1 in _components(ui > 0):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if area < 60 or not (10 <= bh <= 60 and 10 <= bw <= 60):
            continue
        wy0 = max(0, y0 - pad)
        wx0 = max(0, x0 - pad)
        wy1 = min(gray.shape[0], y1 + pad)
        wx1 = min(gray.shape[1], x1 + pad)
        win = gray[wy0:wy1, wx0:wx1]
        for name, g, alpha in lib:
            best = None
            for h in (bh, bh + 4, bh + 8, bh + 12):
                if h < 12:
                    continue
                w = max(6, int(round(g.shape[1] * h / g.shape[0])))
                if h > win.shape[0] or w > win.shape[1]:
                    continue
                tg = resize_for_match(g, h, w)
                ta = resize_for_match(alpha.astype(np.float32), h, w) > 0.5
                if int(ta.sum()) < 25:
                    continue
                score, _ = ncc_map(win, tg, mask=ta.astype(np.float32), min_std=1.0)
                value, (r, c) = peak(score)
                if best is None or value > best[0]:
                    best = (float(value), wy0 + r, wx0 + c, ta.copy(), h)
            if best and best[0] >= min_conf:
                hits.append((best[0], best[1], best[2], best[3], name))
    hits.sort(reverse=True)
    return hits


def wiki_icon_masks(rgb: np.ndarray, *, min_conf: float = 0.72, heights: tuple[int, ...] = tuple(range(20, 62, 2))):
    """用 wiki 原版图标（神像/传送点/浪船/梦之树）做多尺度匹配，返回 [(conf, r, c, mask, name)]。

    实测：按正确比例（传送点高约 38px）匹配真机小地图可得 conf≈0.78；形状缩放是可靠的，
    早先失败只是扫描比例过粗。
    """
    from ..maps.imageops import resize_for_match
    from ..maps.match import ncc_map, peak

    gray = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    hits = []
    for name, g, alpha in _load_wiki_icons():
        best = None
        for h in heights:
            w = max(6, int(round(g.shape[1] * h / g.shape[0])))
            if h > gray.shape[0] or w > gray.shape[1]:
                continue
            tg = resize_for_match(g, h, w)
            ta = resize_for_match(alpha.astype(np.float32), h, w) > 0.5
            if int(ta.sum()) < 30:
                continue
            score, _ = ncc_map(gray, tg, mask=ta.astype(np.float32), min_std=1.0)
            value, (r, c) = peak(score)
            if best is None or value > best[0]:
                best = (float(value), r, c, ta.copy(), h, w)
        if best and best[0] >= min_conf:
            hits.append((best[0], best[1], best[2], best[3], name))
    hits.sort(reverse=True)
    return hits


def pin_icon_mask(rgb: np.ndarray, *, scale: float = 1.0, dilate_px: int = 1) -> np.ndarray:
    """检测小地图上"白色长菱形底座"的 POI 图标，用 wiki 传送点的 alpha 盖掉整个图标。

    真机观察：商店/餐厅/猫脸/星星等图标都画在同一个水滴形白底座上（和传送点同一底座），
    所以不需要逐个认图标——只要找到白底座，就用同一个精确 alpha 盖住（含内部图形）。
    """
    from pathlib import Path

    from PIL import Image

    from ..maps.imageops import resize_for_match

    arr = np.asarray(rgb, dtype=np.int16)
    h, w = arr.shape[:2]
    mx = arr.max(axis=2)
    sat = mx - arr.min(axis=2)
    white = (mx >= 225) & (sat <= 40)
    bh_min, bh_max = int(22 * scale), int(48 * scale)
    bw_min, bw_max = int(16 * scale), int(42 * scale)

    root = Path(__file__).resolve().parents[3] / "assets" / "wiki-icons" / "waypoint.png"
    out = np.zeros((h, w), dtype=bool)
    if not root.exists():
        return out
    a = np.asarray(Image.open(root).convert("RGBA"))
    alpha = a[:, :, 3] > 40
    ys, xs = np.where(alpha)
    pin = alpha[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]

    for area, y0, y1, x0, x1 in _components(white):
        bh, bw = y1 - y0 + 1, x1 - x0 + 1
        if not (bh_min <= bh <= bh_max and bw_min <= bw <= bw_max):
            continue
        if not (0.55 <= bw / float(bh) <= 0.95):
            continue
        if area < int(250 * scale * scale):
            continue
        stamp = resize_for_match(pin.astype(np.float32), bh, bw) > 0.5
        oy = max(0, min(h - bh, y0))
        ox = max(0, min(w - bw, x0))
        out[oy : oy + bh, ox : ox + bw] |= stamp[: min(bh, h - oy), : min(bw, w - ox)]
    return _dilate(out, dilate_px) if out.any() else out


def arrow_heading(rgb: np.ndarray) -> float | None:
    """玩家箭头朝向（度，0=北/上，顺时针）；无法判定返回 None。

    小地图方向锁定时玩家箭头随朝向旋转。做法：
    1) 青色阈值找与中心最近的连通块（箭头本体，去掉白色高光弧）
    2) 箭头尖 = 离质心最远的轮廓点 → 从质心指向它的方向即朝向
    实测（office_roi2，用户目视"正北偏西 15–20°"）：得到 335.8°（≈北偏西 24°）。
    """
    import cv2

    arr = np.asarray(rgb, dtype=np.int16)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return None
    h, w = arr.shape[:2]
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    cyan = ((b > 170) & (g > 150) & (r < 130) & ((b - r) > 90)).astype(np.uint8)
    n, lab, stats, cents = cv2.connectedComponentsWithStats(cyan, connectivity=8)
    if n <= 1:
        return None
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    best_i, best_d = 0, 1e9
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if not (40 <= area <= max(64, int(h * w * 0.08))):
            continue
        d = float(np.hypot(cents[i][0] - cx, cents[i][1] - cy))
        if d < best_d:
            best_i, best_d = i, d
    if best_i == 0 or best_d > min(h, w) * 0.12:
        return None
    blob = (lab == best_i).astype(np.uint8)
    ys, xs = np.where(blob)
    mcx, mcy = float(xs.mean()), float(ys.mean())
    cnts, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    c = max(cnts, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
    dx = c[:, 0] - mcx
    dy = c[:, 1] - mcy
    d2 = dx * dx + dy * dy
    k = int(np.argmax(d2))
    if d2[k] < 9.0:          # 太小，判不了方向
        return None
    heading = float(np.degrees(np.arctan2(dx[k], -dy[k]))) % 360.0
    return round(heading, 1)
