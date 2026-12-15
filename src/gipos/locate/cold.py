"""冷启动搜索：分块 NCC、离线参考包、陆地掩膜、span 候选（从 engine.Locator 抽出的 mixin）。

- 状态（self.region / self.cfg / self.profile / self._rgb / self._frame_mask / self._ref_cache …）
  仍由 Locator 持有；这里只放搜索算法。
- 依赖只向 maps / core：不碰 adapters、不碰总线。
"""

from __future__ import annotations

import time

import numpy as np

from ..core.config import LocateCfg  # noqa: F401
from ..core.errors import MapError  # noqa: F401
from ..maps.canvas import CanvasImage, build_canvas, build_window
from ..maps.imageops import resize_for_match, resize_mask, to_gray
from ..maps.match import ncc_map, ncc_map_multi, peak, top_k
from ..maps.regions import Region  # noqa: F401


def template_px(span_m: float, z: int) -> int:
    from ..maps.geo import k0_for

    return max(5, int(round(span_m * 2.0**z / k0_for())))

class ColdSearchMixin:
    def _cold_cfg(self) -> dict:
        """读该图层的冷启动流程配置（regions.json 的 cold 字段）。"""
        cold = getattr(self.region, "cold", None) or {}
        cfg = {
            "steps": list(cold.get("steps") or (["tiled_gray"] if self.region.id == self._primary_region_id else [])),
            "span": float(cold.get("span") or 120.0),
            "search_z": int(cold.get("search_z", -1)),
            "confirm_z": cold.get("confirm_z", None),
            "conf_min": float(cold.get("conf_min", 0.60)),
            "ratio_min": float(cold.get("ratio_min", 1.0)),
        }
        # 小地图视野随分辨率/UI 比例变化 → profile 可覆盖默认图层的 span
        prof = getattr(self, "profile", None) or getattr(self, "_profile", None)
        if prof is not None and getattr(prof, "span_m", None):
            if self.region.id == (getattr(prof, "region_default", None) or self._primary_region_id):
                cfg["span"] = float(prof.span_m)
        return cfg

    def _cold_ctx(self, gray, conf):
        from ..maps.canvas import build_canvas_rgb

        tp = template_px(conf["span"], conf["search_z"])
        ctx = {
            "gray": gray, "conf": conf, "tp": tp, "z": conf["search_z"],
            "canvas": self._canvas_at(self.region, conf["search_z"]),
            "ref": self._ref_for(self.region),
            "rgb_canvas": None,
        }
        base = getattr(self, "_frame_mask", None)
        ctx["mask"] = resize_mask(base if base is not None else self.mask, tp, tp).astype(np.float32)
        return ctx

    # 每个步骤：ctx → [(score, x, y, 步骤名, 次峰)]

    def _step_canvas_gray(self, ctx):
        c = ctx["canvas"]
        if c is None or c.image.shape[0] <= ctx["tp"]:
            return []
        sc, _ = ncc_map(c.image, resize_for_match(ctx["gray"], ctx["tp"], ctx["tp"]), mask=ctx["mask"], min_std=1.0)
        return self._peaks(sc, c.origin_px, ctx, "canvas_gray")

    def _step_canvas_locnorm(self, ctx):
        import cv2

        c = ctx["canvas"]
        if c is None or c.image.shape[0] <= ctx["tp"]:
            return []

        def locnorm(a, sig=8.0):
            a = np.asarray(a, dtype=np.float32)
            b = cv2.GaussianBlur(a, (0, 0), sig)
            hp = a - b
            return hp / (cv2.GaussianBlur(np.abs(hp), (0, 0), sig * 2) + 3.0)

        sc, _ = ncc_map(locnorm(c.image), resize_for_match(locnorm(ctx["gray"]), ctx["tp"], ctx["tp"]),
                        mask=ctx["mask"], min_std=0.01)
        return self._peaks(sc, c.origin_px, ctx, "canvas_locnorm")

    def _step_canvas_chroma(self, ctx):
        from ..maps.canvas import build_canvas_rgb, chroma

        if self._rgb is None or ctx["ref"] is None:
            return []
        try:
            if ctx["rgb_canvas"] is None:
                ctx["rgb_canvas"] = build_canvas_rgb(self.region, ctx["ref"], ctx["z"], timeout=0.5, log=None)
            rgb_canvas, origin = ctx["rgb_canvas"]
            tp = ctx["tp"]
            tpl_c = chroma(np.stack([resize_for_match(np.asarray(self._rgb)[:, :, c].astype(np.float32), tp, tp)
                                     for c in range(3)], axis=2))
            cw = chroma(rgb_canvas)
            acc = None
            for i in range(2):
                part = ncc_map(cw[:, :, i], tpl_c[:, :, i], mask=ctx["mask"], min_std=0.0005)[0]
                acc = part if acc is None else acc + part
            return self._peaks(acc / 2.0, origin, ctx, "canvas_chroma")
        except Exception:
            return []

    def _peaks(self, sc, origin, ctx, name):
        tp = ctx["tp"]
        peaks = top_k(sc, k=2, min_distance=tp // 2)
        if not peaks:
            return []
        v, (r, c) = peaks[0]
        v2 = float(peaks[1][0]) if len(peaks) > 1 else 0.0
        fx, fy = self.region.px_to_frame(origin[0] + c + tp / 2, origin[1] + r + tp / 2, ctx["z"])
        return [(float(v), float(fx), float(fy), name, v2)]

    def _step_tiled_gray(self, ctx):
        """分块灰度搜索：按 span 候选依次跑，命中达标就早停（避免两个 span 各 10+ 秒）。"""
        conf_min = float(self._cold_cfg().get("conf_min", 0.6))
        spans = list(self.region.span_candidates or (120.0,))
        # 上一帧用的 span（跟丢前的）优先——通常就是当前场景的档
        last_span = getattr(self, "_last_span", None)
        if last_span is None:
            last_span = self._span_memo.get(self.region.id)
        if last_span:
            spans.sort(key=lambda s: 0 if abs(float(s) - float(last_span)) < 1e-6 else 1)
        cands = []
        for span in spans:
            out = self._cold_tiles(ctx["gray"], {}, span=float(span))
            if out is None:
                continue
            cands.append((float(out[0]), float(out[1]), float(out[2]), f"gated_{span:.0f}", 0.0))
            if out[0] >= conf_min:
                break          # 已经达标，不再试其它 span
        return cands

    def _cold_start(self, gray, timings):
        conf = self._cold_cfg()
        if not conf["steps"]:
            return None
        steps = {"canvas_gray": self._step_canvas_gray, "canvas_locnorm": self._step_canvas_locnorm,
                 "canvas_chroma": self._step_canvas_chroma, "tiled_gray": self._step_tiled_gray}
        ctx = self._cold_ctx(gray, conf)
        cands = []
        for name in conf["steps"]:
            fn = steps.get(name)
            if fn is None:
                continue
            cands.extend(fn(ctx))
        if not cands:
            return None
        cands.sort(reverse=True)
        best = cands[0]
        ratio = best[0] / max(1e-6, best[4])
        timings["cold_step"] = best[3]
        try:
            if best[3].startswith("gated_"):
                timings["cold_span"] = float(best[3].split("_", 1)[1])
        except Exception:
            pass
        timings["cold_ratio"] = round(ratio, 2)
        timings.setdefault("cold_span", conf["span"])   # 步骤已记录实际命中的 span 时不要覆盖
        timings["cold_z"] = conf["search_z"]
        if best[0] < conf["conf_min"] or ratio < conf["ratio_min"]:
            return None
        # 可选：更细层级确认
        if conf["confirm_z"] is not None:
            got = self._fine_at(gray, (best[1], best[2]), conf["span"], 6,
                                z_override=conf["confirm_z"], provider=ctx["ref"])
            if got is not None and got[0] >= best[0] - 0.05:
                return (got[0], got[2], got[3])
        return (best[0], best[1], best[2])

    def _ref_for(self, region):
        """取该图层的离线参考包（<ref_dir>/<epoch>/<region_id> 优先，回退共用）。"""
        from pathlib import Path

        from ..maps.offline import OfflineTileProvider

        if getattr(self, "_ref_cache", None) is None:
            self._ref_cache = {}
        if self._ref_cache.get(region.id) is None:
            base = Path(getattr(self.cfg, "ref_dir", "var/tiles-ref"))
            subs = sorted(x for x in base.glob("*") if x.is_dir()) if base.exists() else []
            if not subs:
                return None
            # 只有该图层真的有参考包时才用离线；否则返回 None 让调用方回落网络 provider
            if not (subs[0] / region.id).is_dir():
                return None
            # OfflineTileProvider 的 cache_path 会自动拼上 region.id → root 应为 epoch 目录
            root = str(subs[0])
            self._ref_cache[region.id] = OfflineTileProvider({region.id: region}, root, level_offset=self.level_offset,
                                                             epoch="", log=None)
        return self._ref_cache[region.id]

    def _canvas_at(self, region, z: int):
        from ..maps.canvas import build_canvas

        if getattr(self, "_cold_canvases", None) is None:
            self._cold_canvases = {}
        key = (region.id, z)
        if key not in self._cold_canvases:
            ref = self._ref_for(region)
            try:
                self._cold_canvases[key] = build_canvas(region, ref, z, timeout=0.5, log=None) if ref else None
            except Exception:
                self._cold_canvases[key] = None
        return self._cold_canvases[key]

    def _cold_underground(self, gray: np.ndarray, timings: dict[str, float]):
        """地下等非主图层：离线参考整图搜索，取 max(灰度, 灰度局部归一化, 色度)。"""
        import cv2

        from ..maps.canvas import build_canvas_rgb, chroma

        span = float((self.region.span_candidates or [120.0])[0])
        z = -3
        tp = template_px(span, z)
        canvas = self._canvas_at(self.region, z)
        if canvas is None or canvas.image.shape[0] <= tp:
            return None
        base = getattr(self, "_frame_mask", None)
        mm = resize_mask(base if base is not None else self.mask, tp, tp).astype(np.float32)
        if not (mm > 0).any():
            return None

        def locnorm(a, sig=8.0):
            a = np.asarray(a, dtype=np.float32)
            b = cv2.GaussianBlur(a, (0, 0), sig)
            hp = a - b
            return hp / (cv2.GaussianBlur(np.abs(hp), (0, 0), sig * 2) + 3.0)

        scored = []
        sc, _ = ncc_map(canvas.image, resize_for_match(gray, tp, tp), mask=mm, min_std=1.0)
        scored.append(("gray", sc, canvas.origin_px))
        sc2, _ = ncc_map(locnorm(canvas.image), resize_for_match(locnorm(gray), tp, tp), mask=mm, min_std=0.01)
        scored.append(("locnorm", sc2, canvas.origin_px))
        if self._rgb is not None:
            try:
                ref = self._ref_for(self.region)
                rgb_canvas, rgb_origin = build_canvas_rgb(self.region, ref, z, timeout=0.5, log=None)
                tpl_c = chroma(np.stack([resize_for_match(np.asarray(self._rgb)[:, :, c].astype(np.float32), tp, tp)
                                         for c in range(3)], axis=2))
                cw = chroma(rgb_canvas)
                acc = None
                for i in range(2):
                    part = ncc_map(cw[:, :, i], tpl_c[:, :, i], mask=mm, min_std=0.0005)[0]
                    acc = part if acc is None else acc + part
                scored.append(("chroma", acc / 2.0, rgb_origin))
            except Exception:
                pass

        best = None
        for name, scm, origin in scored:
            peaks = top_k(scm, k=2, min_distance=tp // 2)
            if not peaks:
                continue
            v, (r, c) = peaks[0]
            v2 = float(peaks[1][0]) if len(peaks) > 1 else 0.0
            fx, fy = self.region.px_to_frame(origin[0] + c + tp / 2, origin[1] + r + tp / 2, z)
            cand = (float(v), float(fx), float(fy), name, v2)
            if best is None or cand[0] > best[0]:
                best = cand
        if best is None:
            return None
        ratio = best[0] / max(1e-6, best[4])
        timings["cold_mode"] = best[3]
        timings["cold_ratio"] = round(ratio, 2)
        if ratio < float(getattr(self.cfg, "cold_margin_ratio", 1.8)):
            return None
        return (best[0], best[1], best[2])

    def _cold_tiles(self, gray: np.ndarray, timings: dict[str, float], span: float = 120.0):
        """离线参考分块冷启动：z=-4 陆地过滤 → z=-1 OpenCV 分块匹配 → top-k。"""
        import cv2

        t0_total = time.perf_counter()

        from ..maps.canvas import build_window as _bw
        from ..maps.offline import OfflineTileProvider
        from ..maps.regions import load_regions_json  # noqa: F401  (保持依赖显式)

        # 按当前图层取参考包（分层地图等各自有目录）；取不到再退回已有 provider
        _ref = self._ref_for(self.region)
        if _ref is not None:
            self._ref = _ref
        if getattr(self, "_ref", None) is None:
            from pathlib import Path

            base = Path(getattr(self.cfg, "ref_dir", "var/tiles-ref"))
            subs = sorted(p for p in base.glob("*") if p.is_dir()) if base.exists() else []
            if not subs:
                return None
            root = str(subs[0])
            self._ref = OfflineTileProvider({self.region.id: self.region}, root, level_offset=self.level_offset, log=None)
        if getattr(self, "_land", None) is None:
            from pathlib import Path

            cache = Path(getattr(self.cfg, "land_cache", "var/ref/land_z-4.npz"))
            if cache.exists():
                d = np.load(cache)
                self._land = (d["image"], d["valid"], tuple(d["origin"]))
            else:
                cv4 = build_canvas(self.region, self.provider, -4, log=None)
                cache.parent.mkdir(parents=True, exist_ok=True)
                np.savez_compressed(cache, image=cv4.image.astype(np.float16),
                                    valid=cv4.valid, origin=np.array(cv4.origin_px))
                self._land = (cv4.image, cv4.valid, cv4.origin_px)
        land_img, land_valid, land_origin = self._land

        tile = int(getattr(self.cfg, "cold_tile_px", 3000))
        (fx0, fy0), (fx1, fy1) = self.region.bbox
        px0, py0 = self.region.frame_to_px(fx0, fy0, -1)
        px1, py1 = self.region.frame_to_px(fx1, fy1, -1)
        xs = np.arange(min(px0, px1), max(px0, px1), tile)
        ys = np.arange(min(py0, py1), max(py0, py1), tile)
        tp1 = template_px(span, -1)
        tpl = resize_for_match(gray, tp1, tp1)
        base_mask = getattr(self, "_frame_mask", None)
        mm = resize_mask(base_mask if base_mask is not None else self.mask, tp1, tp1) > 0.5
        if not mm.any():
            return None
        tpl_filled = np.where(mm, tpl, np.float32(tpl[mm].mean())).astype(np.float32)

        hits = []
        for py in ys:
            for px in xs:
                cx, cy = self.region.px_to_frame(px + tile // 2, py + tile // 2, -1)
                c4x, c4y = self.region.frame_to_px(cx, cy, -4)
                # land_valid 与 c4x/c4y 同为 z=-4 像素坐标（build_canvas(-4) 的 origin）——
                # 之前这里多除了 8 → 索引到别处：蒙德/璃月只剩 0.17 侥幸过阈值，须弥/至冬被过滤掉
                r4 = int(c4y - land_origin[1])
                c4 = int(c4x - land_origin[0])
                h4 = tile // 8
                layered = bool((getattr(self.region, "cold", None) or {}).get("layered"))
                if not layered:
                    patch = land_valid[max(0, r4):r4 + h4, max(0, c4):c4 + h4]
                    if patch.size == 0 or patch.mean() < 0.15:
                        continue
                try:
                    win = _bw(self.region, self._ref, -1, (cx, cy), tile // 2)
                except Exception:
                    continue
                if win.tiles_ok < (1 if layered else 4) or win.image.shape[0] <= tp1:
                    continue
                res = cv2.matchTemplate(win.image, tpl_filled, cv2.TM_CCOEFF_NORMED)
                _mn, mx, _ml, ml = cv2.minMaxLoc(res)
                fx, fy = self.region.px_to_frame(win.origin_px[0] + ml[0] + tp1 / 2,
                                                 win.origin_px[1] + ml[1] + tp1 / 2, -1)
                hits.append((float(mx), fx, fy))
        if not hits:
            return None
        hits.sort(reverse=True)
        # 候选先用 z=-1（离线参考，磁盘）验证；只对最佳做一次 z=0 精确认（避免联网拉一片瓦片）
        pre = None
        for _v, fx, fy in hits[: int(getattr(self.cfg, "cold_topk", 5))]:
            got = self._fine_at(gray, (fx, fy), span, 6, z_override=-1, provider=self._ref)
            if got is None:
                continue
            if pre is None or got[0] > pre[0]:
                pre = (got[0], got[2], got[3])
        if pre is None:
            return None
        best = pre
        # z=0 只是"锦上添花"：缺瓦片时按 0.8s 超时快速失败，绝不拖住冷启动
        got = self._fine_at(gray, (pre[1], pre[2]), span, 6, timeout=0.8, provider=self._ref)
        if got is not None and got[0] >= pre[0] - 0.05:
            best = (got[0], got[2], got[3])
        timings["cold_tiles"] = (time.perf_counter() - t0_total) * 1000
        return best

    def _local_cold(self, gray: np.ndarray, timings: dict[str, float],
                    hint: tuple[float, float], radius: float = 250.0):
        """局部粗搜：围绕跟丢前的位置（±radius 米），按候选 span 在 z=-1 精搜一次。
        返回 (conf, margin, x, y, span) 或 None；命中必须 ≥ 冷启动阈值（否则回落全图）。"""
        from ..maps.geo import k0_for

        best = None
        half = int(np.ceil(radius / (k0_for() / 2.0 ** -1))) + 4
        for sp in (self.region.span_candidates or self.cfg.span_table_m):
            sp = float(sp)
            got = self._fine_at(gray, hint, sp, half, z_override=-1, provider=self._ref_for(self.region))
            if got is not None and (best is None or got[0] > best[0]):
                best = (got[0], got[1], got[2], got[3], sp)
        if best is None or best[0] < self._cold_cfg()["conf_min"]:
            return None
        timings["local_cold"] = round(best[0], 3)
        timings["local_cold_span"] = best[4]
        return best

