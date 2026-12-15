"""定位引擎：小地图 → frame 坐标。

流程（docs/localization.md §5）：预处理 → 粗层（z_sweep 双尺度档）→ 精层（z_fine 带掩膜）
→ 置信度/边缘/速度门 → Position。M2 先做单 region（`region_default`），
多层判别（§7.3）留到下一步。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..core.config import LocateCfg
from ..core.errors import MapError
from ..core.events import EventLog
from ..maps.canvas import CanvasImage, build_canvas, build_window
from ..maps.match import ncc_map, ncc_map_multi, peak, top_k
from ..maps.regions import Region, find_candidates
from ..profile.store import Profile
from .rotation import RotationVerdict, check_rotation


# ---------------------------------------------------------------- 图像工具


def to_gray(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb)
    if arr.ndim == 3:
        arr = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    return arr.astype(np.float32)


def _box_mean(img: np.ndarray, f: int) -> np.ndarray:
    if f <= 1:
        return img
    h = img.shape[0] // f * f
    w = img.shape[1] // f * f
    return img[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3), dtype=np.float32)


def resize_bilinear(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    src = np.asarray(img, dtype=np.float32)
    in_h, in_w = src.shape
    if (in_h, in_w) == (out_h, out_w):
        return src.copy()
    ys = (np.arange(out_h, dtype=np.float32) + 0.5) * in_h / out_h - 0.5
    xs = (np.arange(out_w, dtype=np.float32) + 0.5) * in_w / out_w - 0.5
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    fy = (ys - y0)[:, None]
    fx = (xs - x0)[None, :]
    y0c = np.clip(y0, 0, in_h - 1)[:, None]
    y1c = np.clip(y0 + 1, 0, in_h - 1)[:, None]
    x0c = np.clip(x0, 0, in_w - 1)[None, :]
    x1c = np.clip(x0 + 1, 0, in_w - 1)[None, :]
    top = src[y0c, x0c] * (1 - fx) + src[y0c, x1c] * fx
    bot = src[y1c, x0c] * (1 - fx) + src[y1c, x1c] * fx
    return (top * (1 - fy) + bot * fy).astype(np.float32)


def resize_for_match(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    """先整数块均值（抑制混叠）再双线性到目标尺寸。"""
    f = max(1, int(min(img.shape[0] // max(1, out_h), img.shape[1] // max(1, out_w))))
    return resize_bilinear(_box_mean(np.asarray(img, dtype=np.float32), f), out_h, out_w)


def resize_mask(mask: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    m = np.asarray(mask)
    ys = np.clip((np.arange(out_h) + 0.5) * m.shape[0] / out_h, 0, m.shape[0] - 1).astype(int)
    xs = np.clip((np.arange(out_w) + 0.5) * m.shape[1] / out_w, 0, m.shape[1] - 1).astype(int)
    return m[ys[:, None], xs[None, :]]


def template_px(span_m: float, z: int) -> int:
    from ..maps.geo import k0_for

    return max(5, int(round(span_m * 2.0**z / k0_for())))


# ---------------------------------------------------------------- 结果


@dataclass
class LocateResult:
    x: float | None
    y: float | None
    region: str
    span_m: float | None
    confidence: float
    margin: float
    reason: str
    timings: dict[str, float] = field(default_factory=dict)
    scores: dict[str, float] = field(default_factory=dict)
    rotation: RotationVerdict | None = None

    @property
    def accepted(self) -> bool:
        return self.reason == "hit"


class Locator:
    def __init__(
        self,
        region: Region,
        provider,
        profile: Profile,
        cfg: LocateCfg,
        log: EventLog | None = None,
        mask: np.ndarray | None = None,
        backend: str = "auto",
        regions: list[Region] | None = None,
    ) -> None:
        self.region = region
        all_regions = list(regions or [region])
        if region.id not in {r.id for r in all_regions}:
            all_regions.append(region)
        self.regions = {r.id: r for r in all_regions}
        self._canvases: dict[str, CanvasImage] = {}
        self._pending_region: str | None = None
        self._pending_region_count = 0
        self.provider = provider
        self.profile = profile
        self.cfg = cfg
        self.log = log
        self.backend = backend
        self.min_std = float(getattr(cfg, "match_min_std", 2.0))
        self.z_fine_city = int(getattr(cfg, "z_fine_city", 0))
        self.z_coarse_city = int(getattr(cfg, "z_coarse_city", -3))
        self._coarse_canvases: dict[int, CanvasImage] = {}
        self.city_span_max = float(getattr(cfg, "city_span_max", 180.0))
        self.mask = mask if mask is not None else self._geometric_mask()
        self.coarse: CanvasImage | None = None
        self._last: tuple[float, float, float] | None = None  # x, y, ts_mono
        self._rgb: np.ndarray | None = None                   # 当前彩色帧（色度步骤用）
        self.region_memo_path: str | None = None              # 上次成功图层记忆（CLI 注入）
        self.span_memo_path: str | None = None                # 上次成功的 span/位置（跨重启；CLI 注入）
        self._span_memo: dict[str, float] = {}                 # region_id -> 上次成功用的 span
        self._relocate_after: float = 0.0                     # 重定位退避截止（monotonic）
        self._relocate_backoff: float = 1.0                   # 当前退避时长（翻倍增长）
        self._last_hint: tuple[float, float] | None = None      # 跟丢前的上一位置（供局部粗搜）
        self._last_region_id: str = ""                        # 上次成功定位的图层（用于尝试排序）
        self._ref_cache: dict = {}
        self._cold_canvases: dict = {}
        self._pending_jump: tuple[float, float, float, int] | None = None
        self._regime: float | None = None
        self._regime_streak = 0
        self.mode: str = "cold"          # cold | tracking | relocating
        self._last_span: float | None = None
        self._track_failures = 0
        self._drift_at = 0.0
        self._rotation: RotationVerdict | None = None
        self._rotation_at: float = 0.0
        self._stats = {"frames": 0, "hits": 0, "holds": 0}

    # ---- 准备 ----

    def _geometric_mask(self) -> np.ndarray:
        from ..profile.mask import geometric_mask

        return geometric_mask(self.profile.roi.w, self.profile.roi.h)

    def prepare(self, region_id: str | None = None) -> CanvasImage:
        if region_id is not None:
            self.region = self.regions[region_id]
        cached = self._canvases.get(self.region.id)
        if cached is not None:
            self.coarse = cached
            return cached
        t0 = time.perf_counter()
        self.coarse = build_canvas(self.region, self.provider, self.cfg.z_sweep, log=self.log)
        # LRU：最多留 region_canvas_lru 张（每张 ≈3 MB）
        self._canvases[self.region.id] = self.coarse
        while len(self._canvases) > max(1, int(getattr(self.cfg, "region_canvas_lru", 3))):
            oldest = next(iter(self._canvases))
            if oldest == self.region.id and len(self._canvases) > 1:
                oldest = next(k for k in self._canvases if k != self.region.id)
            self._canvases.pop(oldest, None)
        if self.coarse.tiles_ok == 0:
            raise MapError("no tiles for coarse canvas (map unavailable)")
        if self.log is not None:
            self.log.emit("map.ready", cached=self.coarse.tiles_ok, total=self.coarse.tiles_total)
        _ = time.perf_counter() - t0
        return self.coarse

    # ---- 主流程 ----

    def locate(self, rgb: np.ndarray) -> LocateResult:
        """一帧 → 一次定位结果。有历史位置时走跟踪态（只跑精层）。"""
        timings: dict[str, float] = {}
        t_start = time.perf_counter()
        if self._last is None and time.monotonic() < self._relocate_after:
            # 连续重定位失败后的退避：别每帧都跑完整冷启动（1 帧 5–10 s）
            return LocateResult(None, None, self.region.id, None, 0.0, 0.0, "hold", {"backoff": 1.0}, {})
        self._rgb = rgb
        gray = to_gray(rgb)
        mask = self.mask
        if getattr(self.cfg, "use_ui_mask", True) and getattr(rgb, "ndim", 2) == 3 and rgb.shape[2] >= 3:
            from ..profile.mask import ui_mask_with_library

            t_mask = time.perf_counter()
            ui = ui_mask_with_library(np.asarray(rgb))
            timings["ui_mask"] = (time.perf_counter() - t_mask) * 1000
            if ui.shape == gray.shape:
                mask = (ui.astype(np.uint8)) * 255
                self._frame_mask = mask
            # 小地图画面才有：ROI 圆心处的玩家青色箭头。
            # 打开大地图/菜单/过场时圆心没有箭头 → 这一帧不是小地图，直接不算定位帧
            # （否则大图画面会被当成地图内容误配到远处，消费端就会跳到地图外）
            from ..profile.mask import arrow_mask

            t_arrow = time.perf_counter()
            has_arrow = bool(arrow_mask(np.asarray(rgb)).any())
            timings["arrow_presence"] = (time.perf_counter() - t_arrow) * 1000
            if not has_arrow:
                self._on_hold()
                return LocateResult(None, None, self.region.id, None, 0.0, 0.0, "no_minimap",
                                    timings, {"arrow": 0})
        if gray.shape != mask.shape:
            raise MapError(f"frame {gray.shape} != mask {mask.shape}")

        kept = gray[mask > 127]
        std = float(kept.std()) if kept.size else 0.0
        # 站点空白区是「平滑渐变占位图」：方差很高但**几乎没有梯度**。
        # 实测（真实瓦片）：渐变占位 grad≈0.97、常数区 0.03、真实地物 8.37 → 用梯度当门。
        gx = np.abs(np.diff(gray, axis=1)).mean()
        gy = np.abs(np.diff(gray, axis=0)).mean()
        grad = float(gx + gy)
        timings["pre"] = (time.perf_counter() - t_start) * 1000
        if std < self.cfg.tex_min_std or grad < getattr(self.cfg, "tex_min_grad", 2.0):
            self._on_hold()
            return LocateResult(None, None, self.region.id, None, 0.0, 0.0, "no_texture",
                                timings, {"std": std, "grad": round(grad, 2)})

        # 冷启动走离线分块时，不需要 z_sweep 全域画布（那张画布要重试几千个 404，约 50s）
        if self.coarse is None and getattr(self.cfg, "cold_start", "sweep") != "tiles":
            self.prepare()
        if getattr(self.cfg, "cold_start", "sweep") != "tiles" and self.coarse is None:
            self.prepare()

        self._stats["frames"] += 1
        if self._last is not None and self.mode != "relocating":
            tracked = self._track(gray, timings)
            if tracked is not None:
                timings["total"] = (time.perf_counter() - t_start) * 1000
                return tracked
        return self._relocate(gray, timings, t_start)

    # ---- 跟踪态（TRACKING） ----

    def _track(self, gray: np.ndarray, timings: dict[str, float]) -> LocateResult | None:
        """已知上一位置：只在 z_fine 开小窗（±v·dt），不跑粗层。"""
        assert self._last is not None
        t0 = time.perf_counter()
        dt = min(max(time.monotonic() - self._last[2], 0.5), 1.0)
        span = self._last_span or (self.region.span_candidates or self.cfg.span_table_m)[0]
        # 搜索半径覆盖「半秒位移」：v_max·dt，再留 4 px 余量
        from ..maps.geo import k0_for

        fine_m_per_px = k0_for() / 2.0**self.z_fine_for(span)
        search_half = int(np.ceil(min(self.cfg.v_max_mps * dt, self.cfg.jump_max_m) / fine_m_per_px)) + 4
        # 视野大的图层（地下 1090 m）在细层上模板本身就有 700+ px，
        # 冷启动的位置误差（±10 m 级）需要更大的搜索余量
        if span > 360.0:
            search_half = max(search_half, 60)
        track_mode = (getattr(self.region, "cold", None) or {}).get("track_mode", "gray")
        # 走离线参考包：地下等图层的瓦片只在参考包里，用网络 provider 会取到空窗口
        best = self._fine_at(gray, (self._last[0], self._last[1]), span, search_half,
                             provider=self._ref_for(self.region), mode=track_mode)
        timings["track_mode"] = track_mode
        timings["track"] = (time.perf_counter() - t0) * 1000
        if best is None:
            self._on_hold()
            return LocateResult(None, None, self.region.id, span, 0.0, 0.0, "low_conf", timings, {})
        conf, margin, x, y = best
        # 粗层级有洞时（站点在地图边缘只给占位图）回退到更细层级再试一次
        if (conf < getattr(self.cfg, "track_confidence_min", 0.65)
                and self.z_fine_for(span) != -1):
            alt = self._fine_at(gray, (self._last[0], self._last[1]), span, search_half,
                                provider=self._ref_for(self.region), mode=track_mode, z_override=-1)
            if alt is not None and alt[0] > conf:
                conf, margin, x, y = alt
                timings["track_fallback_z"] = -1
        # 小地图视野随场景变化（实测：城内 120 m → 出城 360 m）：
        # 当前 span 跟丢时就近用其它 span 候选再试，命中即切换
        if conf < getattr(self.cfg, "track_confidence_min", 0.65):
            for sp in (self.region.span_candidates or ()):
                sp = float(sp)
                if abs(sp - span) < 1.0:
                    continue
                fine_m = k0_for() / 2.0 ** self.z_fine_for(sp)
                half = int(np.ceil(min(self.cfg.v_max_mps * dt, self.cfg.jump_max_m) / fine_m)) + 4
                if sp > 360.0:
                    half = max(half, 60)
                got = self._fine_at(gray, (self._last[0], self._last[1]), sp, half,
                                    provider=self._ref_for(self.region), mode=track_mode)
                if got is not None and got[0] > conf:
                    conf, margin, x, y = got
                    span = sp
                    timings["track_span_switch"] = sp
        # 跟踪态门更严：已知自己在哪，真匹配应该很强；否则宁可重定位
        if conf < getattr(self.cfg, "track_confidence_min", 0.65) or margin < self.cfg.margin_min:
            self._on_hold()
            return LocateResult(None, None, self.region.id, span, conf, margin, "low_conf", timings, {})
        self.mode = "tracking"
        self._accept(x, y, conf, span)
        self._stats["hits"] += 1
        self._maybe_drift_check(gray, x, y, conf, span, timings)
        return LocateResult(x, y, self.region.id, span, conf, margin, "hit", timings, {})

    def _maybe_drift_check(
        self, gray: np.ndarray, x: float, y: float, conf: float, span: float, timings: dict[str, float]
    ) -> None:
        """每 drift_check_s 用（单档）粗层校验一次，防止「卡在错误位置自我确认」。"""
        now = time.monotonic()
        if now - self._drift_at < self.cfg.drift_check_s:
            return
        self._drift_at = now
        t0 = time.perf_counter()
        # 局部复核：在当前位置附近 ±150 m 内重开一次精搜，比全图粗搜便宜两个数量级
        from ..maps.geo import k0_for as _k0

        half_px = int(np.ceil(150.0 / (_k0() / 2.0 ** self.z_fine_for(span)))) + 4
        got = self._fine_at(gray, (x, y), span, half_px)
        timings["drift"] = (time.perf_counter() - t0) * 1000
        if got is None:
            return
        best_score, _margin, fx, fy = got
        if best_score < self.cfg.confidence_min:
            return
        drift_m = float(np.hypot(fx - x, fy - y))
        if drift_m > getattr(self.cfg, "drift_threshold_m", 50.0) and best_score >= conf + 0.02:
            self.mode = "relocating"
            if self.log is not None:
                self.log.emit("locate.relocate", reason="drift", ms=round(timings.get("drift", 0.0), 1))

    # ---- 重定位（COLD / RELOCATING） ----

    def _relocate(self, gray: np.ndarray, timings: dict[str, float], t_start: float) -> LocateResult:
        spans = list(self.region.span_candidates or self.cfg.span_table_m)
        cold = self._last is None
        result = self._relocate_in_region(gray, timings, t_start, spans)
        # 冷启动且本图层不像：换其它候选图层再试一次（地下/渊下宫/活动图）
        cold_min = getattr(self.cfg, "cold_confidence_min", 0.80)
        weak = result.confidence < cold_min or result.reason in ("ambiguous", "low_conf", "no_match")
        # 冷启动失败就尝试其它图层；_try_other_region 内部自带时间预算（不必被预算卡掉）
        if cold and weak:
            alt = self._try_other_region(gray, timings, t_start, spans)
            if alt is not None:
                self._relocate_backoff = 1.0
                self._relocate_after = 0.0
                return alt
        if result.reason != "hit":
            # 连续失败退避：1s → 2s → 4s（上限 relocate_backoff_max_s），避免每帧跑完整冷启动
            self._relocate_after = time.monotonic() + self._relocate_backoff
            self._relocate_backoff = min(
                self._relocate_backoff * 2.0,
                float(getattr(self.cfg, "relocate_backoff_max_s", 5.0)),
            )
        return result

    def _try_other_region(
        self, gray: np.ndarray, timings: dict[str, float], t_start: float, spans: list[float]
    ) -> LocateResult | None:
        """冷启动兜底：在其它 enabled 图层上各跑一次重定位，取最好的那个。"""
        current = self.region
        limit = max(1, int(getattr(self.cfg, "region_candidates_max", 4)))
        best: LocateResult | None = None
        tried = 0
        # 冷启动试其它图层：临时清掉历史位置，否则会被"跳变确认"挡住（那是另一套假设）
        saved_last = self._last
        saved_mode = self.mode
        def _order(kv):
            rid, reg = kv
            if rid == self._last_region_id:
                return (0, rid)
            # 分层地图（室内/地下）通常比其它大图层更可能命中：先试它
            if (getattr(reg, "cold", None) or {}).get("layered") or rid == "layered_all":
                return (1, rid)
            return (2, rid)

        ordered = sorted(self.regions.items(), key=_order)
        t_other = time.perf_counter()
        other_budget = float(getattr(self.cfg, "other_regions_budget_s", 25.0))
        for rid, region in ordered:
            if rid == current.id or not region.enabled or tried >= limit - 1:
                continue
            if time.perf_counter() - t_other > other_budget:
                break          # 试其它图层自身的预算（不影响主图层）
            tried += 1
            if getattr(self.cfg, "cold_start", "sweep") == "tiles":
                # 用离线参考探测该图层（不建 z_sweep 画布：那要 50–80 秒）
                saved_region = self.region
                self.region = region
                cold_cfg = getattr(region, "cold", None) or {}
                thresh = float(cold_cfg.get("conf_min")
                               or (getattr(self.cfg, "cold_confidence_min", 0.60) if region.id == "teyvat"
                                   else getattr(self.cfg, "cold_confidence_min", 0.70)))
                got_span = float(cold_cfg.get("span", 120.0))
                try:
                    if "tiled_gray" in (cold_cfg.get("steps") or []) or region.id == "teyvat":
                        # 主图层 / 分层地图（chunk 烘焙成瓦片）：逐 span 候选跑分块搜索；
                        # 一旦达到阈值就早停（合并分层图层 bbox 很大，每个 span 都要扫很多窗口）
                        got = None
                        for sp in (region.span_candidates or [120.0]):
                            out = self._cold_tiles(gray, timings, float(sp))
                            if out is not None and (got is None or out[0] > got[0]):
                                got = out
                                got_span = float(sp)
                            if got is not None and got[0] >= thresh:
                                break
                    else:
                        got = self._cold_underground(gray, timings)
                except Exception:
                    got = None
                finally:
                    self.region = saved_region
                if got is not None and got[0] >= thresh:
                    alt = LocateResult(got[1], got[2], region.id, got_span, got[0], 0.0, "hit", timings, {})
                    if best is None or alt.confidence > best.confidence:
                        best = alt
                    if best.confidence >= 0.75:
                        break          # 强命中，没必要再试其它图层
                continue
            try:
                self.prepare(rid)
            except Exception:
                continue
            self._last = None
            self.mode = "relocating"
            alt = self._relocate_in_region(gray, timings, t_start, list(region.span_candidates or spans))
            if alt.reason == "hit" and (best is None or alt.confidence > best.confidence):
                best = alt
        if best is None:
            # 恢复原图层与历史状态
            self._last = saved_last
            self.mode = saved_mode
            try:
                self.prepare(current.id)
            except Exception:
                pass
            return None
        # 真正切到命中的图层，否则下一帧又会从原图层重来（实测每帧 7–10 秒）
        target = self.regions.get(best.region)
        if target is not None and target.id != current.id:
            self.region = target
            self.coarse = None
            self._last = None
            span = float((getattr(target, "cold", None) or {}).get("span", 120.0))
            self._accept(best.x, best.y, best.confidence, span)
            self.mode = "tracking"
        if self.log is not None:
            self.log.emit("source.region_switch", **{"from": current.id, "to": best.region, "ncc": round(best.confidence, 3), "reason": "cold"})
        return best

    # ---- 冷启动：步骤模块化（按区域配置组合） ----

    def _cold_cfg(self) -> dict:
        """读该图层的冷启动流程配置（regions.json 的 cold 字段）。"""
        cold = getattr(self.region, "cold", None) or {}
        cfg = {
            "steps": list(cold.get("steps") or (["tiled_gray"] if self.region.id == "teyvat" else [])),
            "span": float(cold.get("span") or 120.0),
            "search_z": int(cold.get("search_z", -1)),
            "confirm_z": cold.get("confirm_z", None),
            "conf_min": float(cold.get("conf_min", 0.60)),
            "ratio_min": float(cold.get("ratio_min", 1.0)),
        }
        # 小地图视野随分辨率/UI 比例变化 → profile 可覆盖默认图层的 span
        prof = getattr(self, "profile", None) or getattr(self, "_profile", None)
        if prof is not None and getattr(prof, "span_m", None):
            if self.region.id == getattr(prof, "region_default", "teyvat"):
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
            self._ref_cache[region.id] = OfflineTileProvider({region.id: region}, root, level_offset=13,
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
            self._ref = OfflineTileProvider({self.region.id: self.region}, root, level_offset=13, log=None)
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

    def _relocate_in_region(
        self, gray: np.ndarray, timings: dict[str, float], t_start: float, spans: list[float]
    ) -> LocateResult:
        t0 = time.perf_counter()
        if getattr(self.cfg, "cold_start", "sweep") == "tiles":
            timings["_cold_t0"] = (time.perf_counter() - t_start) * 1000
            # 跟丢时若有上一位置：先在 ±250 m 内做局部粗搜（快，能区分"走路缩放"与"传送"）
            if self._last_hint is not None:
                hint = self._last_hint
                self._last_hint = None
                got = self._local_cold(gray, timings, hint)
                if got is not None:
                    timings["total"] = (time.perf_counter() - t_start) * 1000
                    self._accept(got[2], got[3], got[0], got[4])
                    self.mode = "tracking"
                    self._stats["hits"] += 1
                    return LocateResult(got[2], got[3], self.region.id, got[4], got[0], got[1], "hit", timings, {})
            try:
                cold = self._cold_start(gray, timings)
            except Exception:
                cold = None
            if cold is not None and cold[0] >= self._cold_cfg()["conf_min"]:
                timings["total"] = (time.perf_counter() - t_start) * 1000
                self._accept(cold[1], cold[2], cold[0], float(timings.get("cold_span", self._cold_cfg()["span"])))
                self.mode = "tracking"
                self._stats["hits"] += 1
                return LocateResult(cold[1], cold[2], self.region.id, self._cold_cfg()["span"], cold[0], 0.0, "hit", timings, {})
            # 冷启动没达标：直接判歧义（宁可不发），不回落全图粗搜（那会联网建画布，几十秒）
            timings["total"] = (time.perf_counter() - t_start) * 1000
            self._on_hold()
            return LocateResult(None, None, self.region.id, None, 0.0, 0.0, "ambiguous", timings,
                                {"cold_conf": 0.0 if cold is None else round(cold[0], 3)})
        coarse_results = self._coarse_search(gray, spans)
        timings["coarse"] = (time.perf_counter() - t0) * 1000
        if not coarse_results:
            timings["total"] = (time.perf_counter() - t_start) * 1000
            if self._last is not None:
                # 本图层已经不像了：用上一位置在候选图层里找更像的那张图（切层/地下）
                span = self._last_span or spans[0]
                switched = self._maybe_switch_region(gray, self._last[0], self._last[1], 0.0, span, timings)
                if switched is not None:
                    region, conf, x, y = switched
                    self.mode = "tracking"
                    self._accept(x, y, conf, span)
                    self._stats["hits"] += 1
                    return LocateResult(x, y, region.id, span, conf, self.cfg.margin_min, "hit", timings, {})
            self._on_hold()
            return LocateResult(None, None, self.region.id, None, 0.0, 0.0, "ambiguous", timings, {})

        t0 = time.perf_counter()
        ambiguous = {"flag": False}
        best = self._fine_search(gray, coarse_results, spans, timings, ambiguous)
        timings["fine"] = (time.perf_counter() - t0) * 1000
        timings["total"] = (time.perf_counter() - t_start) * 1000
        if best is None:
            self._on_hold()
            reason = "ambiguous" if ambiguous["flag"] else "low_conf"
            return LocateResult(None, None, self.region.id, None, 0.0, 0.0, reason, timings, {})

        conf, margin, x, y, span = best
        if conf < self.cfg.confidence_min or margin < self.cfg.margin_min:
            self._on_hold()
            return LocateResult(None, None, self.region.id, span, conf, margin, "low_conf", timings, {})
        if self._last is not None:
            dt = min(max(time.monotonic() - self._last[2], 0.5), 1.0)
            gate = min(self.cfg.v_max_mps * dt, self.cfg.jump_max_m)
            if float(np.hypot(x - self._last[0], y - self._last[1])) > gate:
                # 跳变但不强：先怀疑是"换了图层"而不是"真的传送"，在上一位置比一次贴图
                if conf < getattr(self.cfg, "jump_confidence_min", 0.75):
                    switched = self._maybe_switch_region(
                        gray, self._last[0], self._last[1], 0.0, span, timings
                    )
                    if switched is not None:
                        region, sconf, sx, sy = switched
                        self.mode = "tracking"
                        self._accept(sx, sy, sconf, span)
                        self._stats["hits"] += 1
                        return LocateResult(sx, sy, region.id, span, sconf, self.cfg.margin_min, "hit", timings, {})
                if not self._confirm_jump(x, y, conf):
                    return LocateResult(None, None, self.region.id, span, conf, margin, "jump", timings, {})
        switched = self._maybe_switch_region(gray, x, y, conf, span, timings)
        if switched is not None:
            _region, conf, x, y = switched
            margin = max(margin, self.cfg.margin_min)
        self.mode = "tracking"
        self._accept(x, y, conf, span)
        self._stats["hits"] += 1
        self._maybe_check_rotation(gray, gray, x, y, span)
        return LocateResult(x, y, self.region.id, span, conf, margin, "hit", timings, {})

    def _load_span_memo(self) -> None:
        if not self.span_memo_path:
            return
        from pathlib import Path

        p = Path(self.span_memo_path)
        if not p.exists():
            return
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2:
                    self._span_memo[parts[0]] = float(parts[1])
        except Exception:
            pass

    def _accept(self, x: float, y: float, conf: float, span: float) -> None:
        self._last = (x, y, time.monotonic())
        self._last_hint = None
        self._last_span = span
        if self._span_memo.get(self.region.id) != span:
            self._span_memo[self.region.id] = float(span)
            if self.span_memo_path:
                from pathlib import Path

                try:
                    Path(self.span_memo_path).write_text(
                        "\n".join(f"{k} {v:.1f}" for k, v in self._span_memo.items()), encoding="utf-8")
                except Exception:
                    pass
        self._track_failures = 0
        self._last_region_id = self.region.id
        if self.region_memo_path:
            from pathlib import Path

            try:
                Path(self.region_memo_path).write_text(self.region.id, encoding="utf-8")
            except Exception:
                pass

    def _on_hold(self) -> None:
        """记录一次"没发新位置"。有历史位置时累计失败，够数就转重定位。"""
        self._stats["holds"] += 1
        if self._last is None:
            return
        self._track_failures += 1
        # 跟丢了就立刻允许下一帧做漂移校验（50–90 ms），不必等满 drift_check_s
        self._drift_at = 0.0
        threshold = getattr(self.cfg, "track_fail_to_relocate", 3)
        if self._track_failures >= threshold and self.mode != "relocating":
            self.mode = "relocating"
            # 跟丢前留个上一位置：重定位先做"局部粗搜"（±250 m），
            # 走路时小地图缩放走这条，真传送/切区域超过半径后会自动回落全图冷启动
            self._last_hint = (self._last[0], self._last[1])
            # 跟丢后按"冷启动"重来：这样重定位才会尝试其它图层（传送回地表时需要），
            # 也不会被跳变门挡住（那是给"同一图层内瞬移"用的另一套假设）
            self._last = None
            if self.log is not None:
                self.log.emit("locate.relocate", reason="track_fail")

    # ---- 粗层 ----

    def z_coarse_for(self, spans: list[float]) -> int:
        """城区档（小尺度）用更细的粗搜层；不然 120 m 在 z=-5 只有 5–10 px 模板，等于瞎猜。

        实测（蒙德城）：z=-3 粗搜 span=120 模板 20 px → 真位置 0.754，次佳 0.554（差 0.20）；
        z=-5 时真位置根本进不了前 8。
        """
        return self.z_coarse_city if spans and max(spans) <= self.city_span_max else self.cfg.z_sweep

    def _coarse_canvas_at(self, z: int) -> CanvasImage:
        # z_sweep 的那张由 prepare() 建好并进了 region LRU：优先复用，避免重复构建
        if z == self.cfg.z_sweep and self._canvases.get(self.region.id) is not None:
            return self._canvases[self.region.id]
        cached = self._coarse_canvases.get(z)
        if cached is None:
            cached = build_canvas(self.region, self.provider, z, log=self.log)
            self._coarse_canvases[z] = cached
            if self.log is not None:
                self.log.emit("map.ready", cached=cached.tiles_ok, total=cached.tiles_total)
        return cached

    def _coarse_search(
        self, gray: np.ndarray, spans: list[float]
    ) -> list[tuple[float, float, int, int]]:
        """返回 [(score, span, row, col), ...]，按分数降序。"""
        z = self.z_coarse_for(spans)
        canvas = self._coarse_canvas_at(z)
        self.coarse = canvas  # 后续 frame_at / 漂移校验必须用同一张画布
        templates: list[tuple[np.ndarray, None]] = []
        for span in spans:
            px = template_px(span, z)
            templates.append((resize_for_match(gray, px, px), None))
        scores = ncc_map_multi(canvas.image, templates, backend=self.backend, min_std=self.min_std)
        out: list[tuple[float, float, int, int]] = []
        for idx, ((score_map, _backend), span) in enumerate(zip(scores, spans)):
            tpl_shape = templates[idx][0].shape
            for value, (row, col) in top_k(score_map, k=self.cfg.coarse_topk, min_distance=4):
                if value < 0.30:
                    continue
                if not self._window_valid(canvas.valid, row, col, tpl_shape):
                    continue
                out.append((float(value), float(span), int(row), int(col)))
        out.sort(key=lambda item: -item[0])
        return out[: self.cfg.coarse_topk]

    @staticmethod
    def _window_valid(valid: np.ndarray, row: int, col: int, tpl_shape: tuple[int, int]) -> bool:
        h, w = tpl_shape
        patch = valid[row : row + h, col : col + w]
        return patch.size > 0 and float(patch.mean()) >= 0.9

    # ---- 精层 ----

    def z_fine_for(self, span: float) -> int:
        """城区档（小尺度）需要更细的层：120 m 在 z=-1 只有 80 px，细节被抹平（真机实测 0.32 → 0.62）。

        图层可在 regions.json 的 cold.track_z 里覆盖（例：地下图层最细只有 z=-1，
        用 z=0 跟踪会拿到空瓦片 → 一直 low_conf）。
        """
        override = (getattr(self.region, "cold", None) or {}).get("track_z")
        if override is not None:
            return int(override)
        return self.z_fine_city if span <= self.city_span_max else self.cfg.z_fine

    def _fine_at(
        self,
        gray: np.ndarray,
        center: tuple[float, float],
        span: float,
        search_half: int,
        region: Region | None = None,
        z_override: int | None = None,
        timeout: float = 3.0,
        provider=None,
        mode: str = "gray",
    ) -> tuple[float, float, float, float] | None:
        """在 frame 点 center 附近做一次 z_fine 掩膜 NCC，返回 (conf, margin, x, y)。"""
        region = region or self.region
        z = z_override if z_override is not None else self.z_fine_for(span)
        tpl_px = template_px(span, z)
        half = search_half + tpl_px // 2 + 2
        window = build_window(region, provider or self.provider, z, center, half, log=self.log, timeout=timeout)
        if window.tiles_ok == 0:
            return None
        tpl = resize_for_match(gray, tpl_px, tpl_px)
        base_mask = getattr(self, "_frame_mask", None)
        mask = resize_mask(base_mask if base_mask is not None else self.mask, tpl_px, tpl_px)
        win_img = window.image
        min_std = self.min_std
        if mode == "locnorm":
            import cv2

            def _ln(a, sig=8.0):
                a = np.asarray(a, dtype=np.float32)
                b = cv2.GaussianBlur(a, (0, 0), sig)
                hp = a - b
                return hp / (cv2.GaussianBlur(np.abs(hp), (0, 0), sig * 2) + 3.0)

            win_img, tpl, min_std = _ln(win_img), _ln(tpl), 0.01
        elif mode == "chroma" and self._rgb is not None:
            from ..maps.canvas import build_window_rgb, chroma

            rgb_win, origin_rgb = build_window_rgb(region, provider or self.provider, z, center, half,
                                                   timeout=timeout)
            if rgb_win.shape[0] >= tpl_px and rgb_win.shape[1] >= tpl_px:
                rgb_tpl = chroma(np.stack([resize_for_match(np.asarray(self._rgb)[:, :, k].astype(np.float32), tpl_px, tpl_px)
                                            for k in range(3)], axis=2))
                cw = chroma(rgb_win)
                score = None
                for k in range(2):
                    part = ncc_map(cw[:, :, k], rgb_tpl[:, :, k], mask=mask, min_std=0.0005)[0]
                    score = part if score is None else score + part
                score = score / 2.0
                value, (r, c) = peak(score)
                peaks = top_k(score, k=2, min_distance=max(4, tpl_px // 2))
                margin = float(peaks[0][0] - peaks[1][0]) if len(peaks) > 1 else float(peaks[0][0])
                px = origin_rgb[0] + c + tpl_px / 2.0
                py = origin_rgb[1] + r + tpl_px / 2.0
                x, y = region.px_to_frame(px, py, z)
                return (float(value), margin, float(x), float(y))
        score, _ = ncc_map(win_img, tpl, mask=mask, backend=self.backend, min_std=min_std)
        value, (r, c) = peak(score)
        peaks = top_k(score, k=2, min_distance=max(4, tpl_px // 2))
        margin = float(peaks[0][0] - peaks[1][0]) if len(peaks) > 1 else float(peaks[0][0])
        px = window.origin_px[0] + c + tpl_px / 2.0
        py = window.origin_px[1] + r + tpl_px / 2.0
        x, y = region.px_to_frame(px, py, z)
        return (float(value), margin, float(x), float(y))

    def _fine_search(
        self,
        gray: np.ndarray,
        candidates: list[tuple[float, float, int, int]],
        spans: list[float],
        timings: dict[str, float],
        ambiguous: dict[str, bool] | None = None,
    ) -> tuple[float, float, float, float, float] | None:
        """对前几个粗候选做 z_fine 局部精搜，返回 (conf, margin, x, y, span)。"""
        assert self.coarse is not None
        best: tuple[float, float, float, float, float] | None = None
        verified: list[tuple[float, float, float, float, float]] = []
        tried: list[tuple[float, float]] = []
        verify_n = max(1, int(getattr(self.cfg, "coarse_verify_topk", 6)))
        for coarse_value, span, row, col in candidates[:verify_n]:
            # 同一个峰只验证一次（同一 span 也可能有多个候选峰）
            if any(abs(row - r0) <= 2 and abs(col - c0) <= 2 for r0, c0 in tried):
                continue
            tried.append((row, col))
            # 粗层峰值 → frame 坐标
            fx, fy = self.coarse.frame_at(
                row + template_px(span, self.coarse.z) / 2.0,
                col + template_px(span, self.coarse.z) / 2.0,
                self.region,
            )
            from ..maps.geo import k0_for

            coarse_m_per_px = k0_for() / 2.0**self.coarse.z
            fine_m_per_px = k0_for() / 2.0**self.z_fine_for(span)
            search_half = int(np.ceil((2.0 * coarse_m_per_px) / fine_m_per_px)) + 4
            got = self._fine_at(gray, (fx, fy), span, search_half)
            if got is None:
                continue
            value, margin, x, y = got
            entry = (float(value), float(margin), float(x), float(y), float(span))
            verified.append(entry)
            if best is None or entry[0] > best[0]:
                best = entry
        timings["fine_windows"] = float(len(tried))
        # 唯一性由「验证」决定：另一个相距很远的位置若几乎同分，就是重复纹理 → 拒答
        if best is not None and len(verified) > 1:
            others = [
                v for v in verified
                if v is not best and v[0] >= best[0] - self.cfg.margin_min
                and float(np.hypot(v[2] - best[2], v[3] - best[3])) > self.cfg.agree_m
            ]
            if others:
                timings["ambiguous"] = 1.0
                if ambiguous is not None:
                    ambiguous["flag"] = True
                if self.log is not None:
                    self.log.emit(
                        "locate.region_ambiguous",
                        scores=f"{best[0]:.3f}/{others[0][0]:.3f}",
                    )
                return None
        return best

    # ---- 多层判别（FR-14） ----

    def _maybe_switch_region(
        self,
        gray: np.ndarray,
        x: float,
        y: float,
        baseline_conf: float,
        span: float,
        timings: dict[str, float],
    ) -> tuple[Region, float, float, float] | None:
        """在同一 frame 位置上比较其它候选 region 的贴图：谁更像就切到谁（FR-14）。

        实测依据（docs/geo.md §2.2）：地表与地下共享画布几何，同一 (x,y) 上纹理不同，
        所以「在同一位置各跑一次精层 NCC」就是最直接的判别方式，不需要额外搜索。
        """
        max_regions = max(1, int(getattr(self.cfg, "region_candidates_max", 4)))
        candidates = find_candidates(
            self.regions.values(), x, y, confirmed=self.region.id, limit=max_regions
        )
        if len(candidates) <= 1:
            return None
        t0 = time.perf_counter()
        best_region: Region = self.region
        best_conf = baseline_conf
        best_xy = (x, y)
        for region in candidates:
            if region.id == self.region.id:
                continue
            got = self._fine_at(gray, (x, y), span, 4, region=region)
            if got is None:
                continue
            rconf, _rmargin, rx, ry = got
            if rconf > best_conf + self.cfg.region_strong_margin and rconf >= self.cfg.confidence_min:
                best_region, best_conf, best_xy = region, rconf, (rx, ry)
        timings["region_probe"] = (time.perf_counter() - t0) * 1000
        if best_region.id == self.region.id:
            self._pending_region = None
            self._pending_region_count = 0
            return None
        if self._pending_region == best_region.id:
            self._pending_region_count += 1
        else:
            self._pending_region = best_region.id
            self._pending_region_count = 1
        if self._pending_region_count < self.cfg.region_switch_frames:
            # 已有更强的候选图层：下一帧直接重定位再判一次，别在错误图层上继续跟踪
            self.mode = "relocating"
            return None
        old = self.region.id
        self.region = best_region
        self._pending_region = None
        self._pending_region_count = 0
        if self.log is not None:
            self.log.emit(
                "source.region_switch",
                **{"from": old, "to": best_region.id, "ncc": round(best_conf, 3), "reason": "strong"},
            )
        try:
            self.prepare(best_region.id)
        except Exception:
            pass
        return (best_region, best_conf, best_xy[0], best_xy[1])

    # ---- 跳变确认 ----

    def _confirm_jump(self, x: float, y: float, conf: float) -> bool:
        if self._pending_jump is None:
            self._pending_jump = (x, y, conf, 1)
            return False
        px, py, _pc, count = self._pending_jump
        if np.hypot(x - px, y - py) <= self.cfg.agree_m:
            count += 1
            self._pending_jump = (x, y, conf, count)
            if count >= self.cfg.jump_confirm_frames and conf >= 0.7:
                self._pending_jump = None
                if self.log is not None:
                    self.log.emit("locate.jump_accepted", **{"from": f"{px:.0f},{py:.0f}", "to": f"{x:.0f},{y:.0f}", "conf": conf})
                return True
            return False
        self._pending_jump = (x, y, conf, 1)
        return False

    # ---- 方向检测 ----

    def _maybe_check_rotation(self, gray: np.ndarray, _gray2: np.ndarray, x: float, y: float, span: float) -> None:
        if self.cfg.rotation_check != "auto":
            return
        now = time.monotonic()
        if now - self._rotation_at < self.cfg.rotation_check_s:
            return
        self._rotation_at = now
        tpl_px = template_px(span, self.cfg.z_coarse)
        tpl = resize_for_match(gray, tpl_px, tpl_px)
        base_mask = getattr(self, "_frame_mask", None)
        mask = resize_mask(base_mask if base_mask is not None else self.mask, tpl_px, tpl_px)
        window = build_window(self.region, self.provider, self.cfg.z_coarse, (x, y), tpl_px, log=self.log)
        if window.tiles_ok == 0:
            return
        verdict = check_rotation(
            window.image,
            tpl,
            mask,
            angles_deg=self.cfg.rotation_angles_deg,
            margin=self.cfg.rotation_margin,
            backend=self.backend,
        )
        self._rotation = verdict
        if self.log is not None:
            if not verdict.locked:
                self.log.emit(
                    "locate.rotation_detected",
                    best_deg=verdict.best_deg,
                    score0=verdict.score0,
                    score_best=verdict.score_best,
                )

    # ---- 杂项 ----

    def health(self) -> dict[str, object]:
        return {
            "region": self.region.id,
            "mode": self.mode,
            "state": "locating",
            "frames": self._stats["frames"],
            "hits": self._stats["hits"],
            "holds": self._stats["holds"],
            "rotation": self._rotation.as_dict() if self._rotation else None,
            "coarse_ready": None if self.coarse is None else self.coarse.coverage,
            "track_failures": self._track_failures,
            "last_span": self._last_span,
        }

    def rotation_locked(self) -> bool:
        return self._rotation is None or self._rotation.locked
