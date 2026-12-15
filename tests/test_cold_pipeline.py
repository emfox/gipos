"""冷启动流程（步骤模块化）的单元测试与集成测试。

覆盖：
- _cold_cfg 读取 regions.json 的 cold 配置、缺省回退
- 各步骤在缺画布/缺参考包时不崩、返回空
- _peaks 的画布坐标 → frame 坐标换算
- 判据（conf_min / ratio_min）的通过与否决
- 集成：用一个临时"离线参考包"跑完整 _cold_start，能定位到设计位置
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from gipos.core.config import LocateCfg
from gipos.locate.engine import Locator, template_px
from gipos.maps.regions import Region

try:  # 包内导入（python -m unittest tests.test_cold_pipeline）
    from .test_locate import ProceduralTileProvider, make_profile
except ImportError:  # discover -s tests 时模块是顶层
    from test_locate import ProceduralTileProvider, make_profile

K0 = 0.7489
SIZE_M = 4096.0


def make_region(with_cold: dict | None = None) -> Region:
    """一块 4096 m 见方的合成图层（center 在原点）。"""
    return Region(
        id="coldtest",
        site_key="coldtest",
        code="coldtest",
        extend=None,
        center=(0.0, 0.0),
        size=(SIZE_M, SIZE_M),
        tiles_offset=(0.0, 0.0),
        bbox=((-SIZE_M / 2, -SIZE_M), (SIZE_M / 2, 0.0)),
        bbox_source="size",
        span_candidates=(1080.0,),
        zoom_range=(-3, 0),
        cold=with_cold,
    )


class ColdCfgTest(unittest.TestCase):
    def setUp(self):
        self.region = make_region({"steps": ["canvas_gray"], "span": 777.0, "search_z": -2, "conf_min": 0.55})
        self.loc = Locator(self.region, ProceduralTileProvider({"coldtest": self.region}), make_profile(), LocateCfg(use_ui_mask=False, ref_dir="/nonexistent-ref"))

    def test_reads_region_config(self):
        cfg = self.loc._cold_cfg()
        self.assertEqual(cfg["steps"], ["canvas_gray"])
        self.assertAlmostEqual(cfg["span"], 777.0)
        self.assertEqual(cfg["search_z"], -2)
        self.assertAlmostEqual(cfg["conf_min"], 0.55)

    def test_falls_back_without_config(self):
        import dataclasses

        region = dataclasses.replace(make_region(None), id="teyvat")
        loc = Locator(region, ProceduralTileProvider({"teyvat": region}), make_profile(), LocateCfg(use_ui_mask=False, ref_dir="/nonexistent-ref"))
        cfg = loc._cold_cfg()
        self.assertEqual(cfg["steps"], ["tiled_gray"])  # 主图层默认走分块
        self.assertAlmostEqual(cfg["span"], 120.0)


class StepRobustnessTest(unittest.TestCase):
    def setUp(self):
        self.region = make_region({"steps": ["canvas_gray", "canvas_locnorm", "canvas_chroma"], "span": 1080.0, "search_z": -3})
        self.loc = Locator(self.region, ProceduralTileProvider({"coldtest": self.region}), make_profile(), LocateCfg(use_ui_mask=False, ref_dir="/nonexistent-ref"))
        self.gray = np.full((218, 218), 60.0, dtype=np.float32)

    def test_steps_return_empty_without_canvas(self):
        conf = self.loc._cold_cfg()
        ctx = self.loc._cold_ctx(self.gray, conf)
        self.assertIsNone(ctx["canvas"])          # 没有参考包 → 画布为空
        for name in conf["steps"]:
            self.assertEqual(getattr(self.loc, f"_step_{name}")(ctx), [], name)

    def test_cold_start_returns_none_without_pack(self):
        self.assertIsNone(self.loc._cold_start(self.gray, {}))


class PeaksTest(unittest.TestCase):
    def test_peak_maps_back_to_frame(self):
        region = make_region({"steps": [], "span": 1080.0, "search_z": -3})
        loc = Locator(region, ProceduralTileProvider({"coldtest": region}), make_profile(), LocateCfg(use_ui_mask=False, ref_dir="/nonexistent-ref"))
        tp = 64
        sc = np.zeros((200, 200), dtype=np.float32)
        sc[40, 60] = 0.9
        sc[150, 150] = 0.4
        ctx = {"tp": tp, "z": -3}
        out = loc._peaks(sc, (1000.5, 2000.5), ctx, "canvas_gray")
        self.assertEqual(len(out), 1)
        score, fx, fy, name, second = out[0]
        self.assertAlmostEqual(score, 0.9, places=5)
        self.assertEqual(name, "canvas_gray")
        # 画布像素 (row=40, col=60) 的中心 → frame
        exp_x, exp_y = region.px_to_frame(1000.5 + 60 + tp / 2, 2000.5 + 40 + tp / 2, -3)
        self.assertAlmostEqual(fx, exp_x, places=3)
        self.assertAlmostEqual(fy, exp_y, places=3)
        self.assertGreater(second, 0.0)


class GateTest(unittest.TestCase):
    def _loc(self, conf_min: float, ratio_min: float, steps: list[str] | None = None):
        region = make_region({"steps": steps or ["canvas_gray"], "span": 1080.0, "search_z": -3,
                              "conf_min": conf_min, "ratio_min": ratio_min})
        loc = Locator(region, ProceduralTileProvider({"coldtest": region}), make_profile(), LocateCfg(use_ui_mask=False, ref_dir="/nonexistent-ref"))
        loc._step_canvas_gray = lambda ctx: [(0.75, 10.0, 20.0, "canvas_gray", 0.40)]
        return loc

    def test_rejects_below_conf_min(self):
        loc = self._loc(0.80, 1.0)
        self.assertIsNone(loc._cold_start(np.zeros((218, 218), np.float32), {}))

    def test_rejects_below_ratio_min(self):
        loc = self._loc(0.60, 2.0)          # 0.75/0.40 = 1.88 < 2.0
        self.assertIsNone(loc._cold_start(np.zeros((218, 218), np.float32), {}))

    def test_accepts_when_both_pass(self):
        loc = self._loc(0.60, 1.5)          # 1.88 >= 1.5
        out = loc._cold_start(np.zeros((218, 218), np.float32), {})
        self.assertIsNotNone(out)
        self.assertAlmostEqual(out[0], 0.75)

    def test_takes_best_step(self):
        loc = self._loc(0.60, 1.0, ["canvas_gray", "canvas_locnorm"])
        loc._step_canvas_gray = lambda ctx: [(0.71, 0.0, 0.0, "canvas_gray", 0.10)]
        loc._step_canvas_locnorm = lambda ctx: [(0.83, 5.0, 6.0, "canvas_locnorm", 0.20)]
        out = loc._cold_start(np.zeros((218, 218), np.float32), {})
        self.assertAlmostEqual(out[0], 0.83)


class ColdStartIntegrationTest(unittest.TestCase):
    """用临时离线参考包跑完整流程，验证能定位到设计位置。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.region = make_region({"steps": ["canvas_gray"], "span": 1080.0, "search_z": -3,
                                   "conf_min": 0.30, "ratio_min": 1.0})
        self.true_x, self.true_y = 120.0, -300.0
        self._write_pack()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_pack(self):
        from gipos.maps.tiles import TILE_SIZE

        rng = np.random.default_rng(7)
        # 唯一特征：低频噪声 + 若干亮块（避免"线性渐变"导致位置歧义）
        from PIL import ImageFilter

        noise = rng.normal(128, 45, (128, 128)).astype(np.float32)
        base = np.array(Image.fromarray(np.clip(noise, 0, 255).astype(np.uint8))
                        .resize((512, 512), Image.BICUBIC)
                        .filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float32)
        base[300:340, 200:250] = 250
        base[120:150, 380:430] = 20
        base[200:260, 300:320] = 240
        pack = self.root / "epoch"
        zdir = pack / self.region.id / "z-3"
        zdir.mkdir(parents=True)
        for ty in range(2):
            for tx in range(2):
                patch = base[ty * 256:(ty + 1) * 256, tx * 256:(tx + 1) * 256]
                img = Image.fromarray(np.stack([patch] * 3, axis=2).astype(np.uint8))
                img.save(zdir / f"{tx}_{ty}", format="PNG")
        self.pack = pack

    def test_end_to_end_hit(self):
        from gipos.maps.offline import OfflineTileProvider

        region = self.region
        ref = OfflineTileProvider({region.id: region}, self.pack, level_offset=13, epoch="", log=None)
        loc = Locator(region, ProceduralTileProvider({region.id: region}), make_profile(291),
                      LocateCfg(use_ui_mask=False, ref_dir=str(self.pack)))
        loc._ref_cache = {region.id: ref}          # 注入离线包
        loc._cold_canvases = {}

        # 用包里的真实内容做一帧"小地图"：取亮斑附近的窗口
        z = -3
        px, py = region.frame_to_px(self.true_x, self.true_y, z)
        canvas = loc._canvas_at(region, z)
        self.assertIsNotNone(canvas)
        tp = template_px(1080.0, z)
        r = int(round(py - canvas.origin_px[1] - tp / 2))
        c = int(round(px - canvas.origin_px[0] - tp / 2))
        r = max(0, min(r, canvas.image.shape[0] - tp))
        c = max(0, min(c, canvas.image.shape[1] - tp))
        frame = canvas.image[r:r + tp, c:c + tp]
        frame = np.clip(frame, 0, 255).astype(np.uint8)
        frame = np.stack([frame] * 3, axis=2)
        frame = np.array(Image.fromarray(frame).resize((291, 291), Image.LANCZOS))

        out = loc._cold_start(frame[:, :, 0].astype(np.float32), {})
        self.assertIsNotNone(out, "合成参考包里应能命中")
        score, fx, fy = out
        self.assertGreater(score, 0.3)
        self.assertLess(abs(fx - self.true_x), 450.0, f"x 偏差过大: {fx} vs {self.true_x}")
        self.assertLess(abs(fy - self.true_y), 450.0, f"y 偏差过大: {fy} vs {self.true_y}")


class LocalColdSearchTest(unittest.TestCase):
    """跟丢后先做局部粗搜（±250 m）：强匹配才收，弱匹配回落全图冷启动。"""

    def _loc(self):
        region = make_region({"steps": ["tiled_gray"], "span": 120.0, "conf_min": 0.6,
                              "search_z": -1, "track_z": 0, "track_mode": "gray"})
        loc = Locator(region, ProceduralTileProvider({region.id: region}), make_profile(291),
                      LocateCfg(use_ui_mask=False))
        loc._ref_cache = {region.id: object()}      # 避免真的建 provider
        return loc

    def test_local_cold_accepts_strong_match(self):
        loc = self._loc()
        calls = []

        def fake(gray, pos, span, half, **kw):
            calls.append((pos, span, half, kw.get("z_override")))
            return (0.72, 0.05, 100.0, 200.0)

        loc._fine_at = fake
        timings = {}
        got = loc._local_cold(np.zeros((32, 32), dtype=np.float32), timings, (100.0, 210.0))
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got[0], 0.72)
        self.assertEqual(got[4], 1080.0)            # 用的是图层候选 span
        self.assertEqual(calls[0][1], 1080.0)
        self.assertEqual(calls[0][3], -1)           # 局部粗搜固定在 z=-1
        self.assertEqual(timings["local_cold_span"], 1080.0)   # 命中的 span 也要记下来

    def test_local_cold_rejects_weak_match(self):
        loc = self._loc()
        loc._fine_at = lambda *a, **k: (0.55, 0.01, 1.0, 2.0)
        self.assertIsNone(loc._local_cold(np.zeros((32, 32), dtype=np.float32), {}, (0.0, 0.0)))

    def test_hold_sets_hint_and_accept_clears_it(self):
        loc = self._loc()
        loc._last = (10.0, 20.0, time.monotonic())
        loc._track_failures = int(getattr(loc.cfg, "track_fail_to_relocate", 3)) - 1
        loc._on_hold()
        self.assertEqual(loc._last_hint, (10.0, 20.0))   # 清 _last 前留下 hint
        self.assertIsNone(loc._last)
        loc._accept(1.0, 2.0, 0.9, 120.0)
        self.assertIsNone(loc._last_hint)


if __name__ == "__main__":
    unittest.main()
