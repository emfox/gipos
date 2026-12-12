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
from ..maps.regions import Region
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
    ) -> None:
        self.region = region
        self.provider = provider
        self.profile = profile
        self.cfg = cfg
        self.log = log
        self.backend = backend
        self.mask = mask if mask is not None else self._geometric_mask()
        self.coarse: CanvasImage | None = None
        self._last: tuple[float, float, float] | None = None  # x, y, ts_mono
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

    def prepare(self) -> CanvasImage:
        t0 = time.perf_counter()
        self.coarse = build_canvas(self.region, self.provider, self.cfg.z_sweep, log=self.log)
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
        gray = to_gray(rgb)
        mask = self.mask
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

        if self.coarse is None:
            self.prepare()
        assert self.coarse is not None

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

        fine_m_per_px = k0_for() / 2.0**self.cfg.z_fine
        search_half = int(np.ceil(min(self.cfg.v_max_mps * dt, self.cfg.jump_max_m) / fine_m_per_px)) + 4
        best = self._fine_at(gray, (self._last[0], self._last[1]), span, search_half)
        timings["track"] = (time.perf_counter() - t0) * 1000
        if best is None:
            self._on_hold()
            return LocateResult(None, None, self.region.id, span, 0.0, 0.0, "low_conf", timings, {})
        conf, margin, x, y = best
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
        coarse = self._coarse_search(gray, [span])
        timings["drift"] = (time.perf_counter() - t0) * 1000
        if not coarse:
            return
        best_score, best_span, row, col = coarse[0]
        if best_score < self.cfg.confidence_min:
            return
        fx, fy = self.coarse.frame_at(
            row + template_px(best_span, self.cfg.z_sweep) / 2.0,
            col + template_px(best_span, self.cfg.z_sweep) / 2.0,
            self.region,
        )
        drift_m = float(np.hypot(fx - x, fy - y))
        if drift_m > getattr(self.cfg, "drift_threshold_m", 50.0) and best_score >= conf + 0.02:
            self.mode = "relocating"
            if self.log is not None:
                self.log.emit("locate.relocate", reason="drift", ms=round(timings.get("drift", 0.0), 1))

    # ---- 重定位（COLD / RELOCATING） ----

    def _relocate(self, gray: np.ndarray, timings: dict[str, float], t_start: float) -> LocateResult:
        spans = list(self.region.span_candidates or self.cfg.span_table_m)
        t0 = time.perf_counter()
        coarse_results = self._coarse_search(gray, spans)
        timings["coarse"] = (time.perf_counter() - t0) * 1000
        if not coarse_results:
            timings["total"] = (time.perf_counter() - t_start) * 1000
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
                if not self._confirm_jump(x, y, conf):
                    return LocateResult(None, None, self.region.id, span, conf, margin, "jump", timings, {})
        self.mode = "tracking"
        self._accept(x, y, conf, span)
        self._stats["hits"] += 1
        self._maybe_check_rotation(gray, gray, x, y, span)
        return LocateResult(x, y, self.region.id, span, conf, margin, "hit", timings, {})

    def _accept(self, x: float, y: float, conf: float, span: float) -> None:
        self._last = (x, y, time.monotonic())
        self._last_span = span
        self._track_failures = 0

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
            if self.log is not None:
                self.log.emit("locate.relocate", reason="track_fail")

    # ---- 粗层 ----

    def _coarse_search(
        self, gray: np.ndarray, spans: list[float]
    ) -> list[tuple[float, float, int, int]]:
        """返回 [(score, span, row, col), ...]，按分数降序。"""
        assert self.coarse is not None
        canvas = self.coarse
        templates: list[tuple[np.ndarray, None]] = []
        for span in spans:
            px = template_px(span, self.cfg.z_sweep)
            templates.append((resize_for_match(gray, px, px), None))
        scores = ncc_map_multi(canvas.image, templates, backend=self.backend)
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

    def _fine_at(
        self,
        gray: np.ndarray,
        center: tuple[float, float],
        span: float,
        search_half: int,
    ) -> tuple[float, float, float, float] | None:
        """在 frame 点 center 附近做一次 z_fine 掩膜 NCC，返回 (conf, margin, x, y)。"""
        tpl_px = template_px(span, self.cfg.z_fine)
        half = search_half + tpl_px // 2 + 2
        window = build_window(self.region, self.provider, self.cfg.z_fine, center, half, log=self.log)
        if window.tiles_ok == 0:
            return None
        tpl = resize_for_match(gray, tpl_px, tpl_px)
        mask = resize_mask(self.mask, tpl_px, tpl_px)
        score, _ = ncc_map(window.image, tpl, mask=mask, backend=self.backend)
        value, (r, c) = peak(score)
        peaks = top_k(score, k=2, min_distance=max(4, tpl_px // 2))
        margin = float(peaks[0][0] - peaks[1][0]) if len(peaks) > 1 else float(peaks[0][0])
        px = window.origin_px[0] + c + tpl_px / 2.0
        py = window.origin_px[1] + r + tpl_px / 2.0
        x, y = self.region.px_to_frame(px, py, self.cfg.z_fine)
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
                row + template_px(span, self.cfg.z_sweep) / 2.0,
                col + template_px(span, self.cfg.z_sweep) / 2.0,
                self.region,
            )
            from ..maps.geo import k0_for

            coarse_m_per_px = k0_for() / 2.0**self.cfg.z_sweep
            fine_m_per_px = k0_for() / 2.0**self.cfg.z_fine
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
        mask = resize_mask(self.mask, tpl_px, tpl_px)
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
