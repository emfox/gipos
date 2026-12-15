import unittest

import numpy as np

from gipos.core.config import LocateCfg
from gipos.locate.engine import Locator, resize_for_match, template_px
from gipos.maps.procedural import (
    ProceduralTileProvider,
    RenderSpec,
    minimap_mask,
    render_minimap,
)
from gipos.maps.regions import Region
from gipos.profile.store import Profile, Roi

SIZE = 8000.0


def make_region() -> Region:
    k0 = 0.7489
    return Region(
        id="test",
        site_key="test",
        code="test",
        extend=None,
        center=(0.0, 0.0),
        size=(SIZE, SIZE),
        tiles_offset=(0.0, 0.0),
        bbox=((0.0, -SIZE * k0), (SIZE * k0, 0.0)),
        bbox_source="size",
        span_candidates=(360.0,),
    )


def make_profile(side: int = 218) -> Profile:
    return Profile(
        id="fake-218",
        roi=Roi(0, 0, side, side),
        client_size=(side, side),
        rotation_mode="fixed",
        diameter_px=side,
        epoch_at_creation="proc",
    )


class LocatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.region = make_region()
        cls.provider = ProceduralTileProvider({"test": cls.region})
        cls.cfg = LocateCfg(
            span_table_m=[360.0],
            z_sweep=-5,
            z_coarse=-4,
            z_fine=-1,
            confidence_min=0.55,
            margin_min=0.05,
            rotation_check="assume_fixed",
            track_window_px=16,
        use_ui_mask=False)
        cls.locator = Locator(
            cls.region,
            cls.provider,
            make_profile(),
            cls.cfg,
            mask=minimap_mask(218),
            backend="auto",
        )

    def test_prepare_builds_canvas(self):
        canvas = self.locator.prepare()
        self.assertGreater(canvas.tiles_ok, 0)
        self.assertEqual(canvas.tiles_ok, canvas.tiles_total)
        self.assertGreater(canvas.coverage, 0.99)
        self.assertEqual(canvas.z, -5)

    def _locate_settled(self, frame, tries: int = 10):
        """跳变需要连续确认：同一帧喂几次直到接受（等价于原地站着不动）。"""
        result = None
        for _ in range(tries):
            result = self.locator.locate(frame)
            if result.reason == "hit":
                return result
        return result

    def test_recovers_known_positions(self):
        self.locator.prepare()
        truths = [(2000.0, -1500.0), (3500.0, -4000.0), (1000.0, -6000.0), (5000.0, -2000.0)]
        for truth in truths:
            frame = render_minimap(truth, self.region, RenderSpec(span_m=360.0, diameter_px=218))
            result = self._locate_settled(frame)
            self.assertEqual(result.reason, "hit", msg=f"{truth} -> {result.reason} conf={result.confidence:.3f}")
            error = float(np.hypot(result.x - truth[0], result.y - truth[1]))
            self.assertLessEqual(error, 10.0, msg=f"{truth}: error {error:.1f} m, conf {result.confidence:.3f}")

    def test_far_jump_needs_confirmation(self):
        """传送：跟踪丢失 → 重定位 → 跳变需确认；期间不得发出错位置。"""
        self.locator.prepare()
        near = render_minimap((2000.0, -1500.0), self.region, RenderSpec(span_m=360.0, diameter_px=218))
        far = render_minimap((6000.0, -5000.0), self.region, RenderSpec(span_m=360.0, diameter_px=218))
        self.assertEqual(self._locate_settled(near).reason, "hit")
        first = self.locator.locate(far)
        self.assertNotEqual(first.reason, "hit", "传送第一帧不应该直接接受")
        accepted = self._locate_settled(far)
        self.assertEqual(accepted.reason, "hit")
        err = float(np.hypot(accepted.x - 6000.0, accepted.y + 5000.0))
        self.assertLessEqual(err, 10.0, f"jump accepted at wrong place: {err:.1f} m")

    def test_no_texture_is_rejected(self):
        blank = np.zeros((218, 218, 3), dtype=np.uint8)
        result = self.locator.locate(blank)
        self.assertEqual(result.reason, "no_texture")

    def test_noise_is_rejected(self):
        rng = np.random.default_rng(7)
        noise = rng.integers(0, 255, (218, 218, 3), dtype=np.uint8)
        result = self.locator.locate(noise)
        self.assertNotEqual(result.reason, "hit")
        self.assertIsNone(result.x)

    def test_last_accepted_position_is_tracked(self):
        self.locator.prepare()
        truth = (2500.0, -2500.0)
        frame = render_minimap(truth, self.region, RenderSpec(span_m=360.0, diameter_px=218))
        first = self._locate_settled(frame)
        self.assertEqual(first.reason, "hit")
        second = self.locator.locate(frame)
        self.assertEqual(second.reason, "hit")
        self.assertLessEqual(abs(second.x - first.x), 5.0)


class TrackingTest(unittest.TestCase):
    """跟踪态：有历史位置时只跑精层，不跑全域粗搜。"""

    @classmethod
    def setUpClass(cls):
        cls.region = make_region()
        cls.provider = ProceduralTileProvider({"test": cls.region})
        cls.cfg = LocateCfg(
            span_table_m=[360.0],
            z_sweep=-5,
            z_fine=-1,
            confidence_min=0.55,
            margin_min=0.05,
            rotation_check="assume_fixed",
            drift_check_s=100.0,  # 本组不测漂移
        use_ui_mask=False)
        cls.profile = make_profile()

    def make_locator(self):
        locator = Locator(self.region, self.provider, self.profile, self.cfg, mask=minimap_mask(218))
        locator.prepare()
        return locator

    def frame_at(self, truth):
        return render_minimap(truth, self.region, RenderSpec(span_m=360.0, diameter_px=218))

    def test_second_frame_uses_tracking_only(self):
        locator = self.make_locator()
        truth = (2000.0, -1500.0)
        first = locator.locate(self.frame_at(truth))
        self.assertEqual(first.reason, "hit")
        self.assertIn("coarse", first.timings)
        second = locator.locate(self.frame_at(truth))
        self.assertEqual(second.reason, "hit")
        self.assertIn("track", second.timings)
        self.assertNotIn("coarse", second.timings, "跟踪态不应跑全域粗搜")
        self.assertEqual(locator.mode, "tracking")
        self.assertLess(second.timings["track"], first.timings["total"])

    def test_follows_moving_target(self):
        locator = self.make_locator()
        truth = (1000.0, -1000.0)
        self.assertEqual(locator.locate(self.frame_at(truth)).reason, "hit")
        # 每帧 20 m ≈ 25 m/s @0.8 s：在 v_max·dt 门内（40 m 会超出跟踪窗口，那是传送不是跑图）
        for step in range(1, 6):
            moved = (truth[0] + 20.0 * step, truth[1])
            result = locator.locate(self.frame_at(moved))
            self.assertEqual(result.reason, "hit", f"step {step}")
            err = float(np.hypot(result.x - moved[0], result.y - moved[1]))
            self.assertLessEqual(err, 10.0, f"step {step}: {err:.1f} m")

    def test_track_failures_trigger_relocating(self):
        locator = self.make_locator()
        truth = (1500.0, -1200.0)
        self.assertEqual(locator.locate(self.frame_at(truth)).reason, "hit")
        rng = np.random.default_rng(3)
        noise = rng.integers(0, 255, (218, 218, 3), dtype=np.uint8)
        for _ in range(3):
            self.assertNotEqual(locator.locate(noise).reason, "hit")
        self.assertEqual(locator.mode, "relocating")
        # 下一帧回到正常画面应能重定位
        result = locator.locate(self.frame_at(truth))
        self.assertEqual(result.reason, "hit")
        self.assertEqual(locator.mode, "tracking")

    def test_drift_check_runs_and_reports_timing(self):
        cfg = LocateCfg(span_table_m=[360.0], z_sweep=-5, z_fine=-1,
                        confidence_min=0.55, margin_min=0.05,
                        rotation_check="assume_fixed", drift_check_s=0.0, use_ui_mask=False)
        locator = Locator(self.region, self.provider, self.profile, cfg, mask=minimap_mask(218))
        locator.prepare()
        truth = (2500.0, -2500.0)
        locator.locate(self.frame_at(truth))
        second = locator.locate(self.frame_at(truth))
        self.assertIn("drift", second.timings)


class RegionSwitchTest(unittest.TestCase):
    """多层判别：同一 (x,y) 上哪个图层的贴图更像，就切到谁（FR-14）。"""

    @classmethod
    def setUpClass(cls):
        cls.base = make_region()
        cls.under = Region(
            id="under",
            site_key="under",
            code="under",
            extend="test",
            center=cls.base.center,
            size=cls.base.size,
            tiles_offset=cls.base.tiles_offset,
            bbox=cls.base.bbox,
            bbox_source="size",
            overlaps=("test",),
            cave_mask=True,
            span_candidates=(360.0,),
        )
        cls.provider = ProceduralTileProvider(
            {"test": cls.base, "under": cls.under}, variants={"test": 0, "under": 1}
        )
        cls.cfg = LocateCfg(
            span_table_m=[360.0], z_sweep=-5, z_fine=-1,
            confidence_min=0.55, margin_min=0.05,
            rotation_check="assume_fixed", drift_check_s=100.0,
            region_strong_margin=0.10, region_switch_frames=2,
        use_ui_mask=False)
        cls.profile = make_profile(218)
        cls.truth = (2000.0, -1500.0)

    def make_locator(self):
        locator = Locator(
            self.base, self.provider, self.profile, self.cfg,
            mask=minimap_mask(218), regions=[self.base, self.under],
        )
        locator.prepare()
        return locator

    def frame(self, variant: int):
        return render_minimap(self.truth, self.base, RenderSpec(span_m=360.0, diameter_px=218), variant=variant)

    def test_switches_to_the_matching_layer(self):
        """一开始就在另一层：重定位阶段比较两套贴图 → 2 帧内切过去。"""
        locator = self.make_locator()
        results = [locator.locate(self.frame(1)) for _ in range(3)]
        self.assertEqual(locator.region.id, "under", [r.reason for r in results])
        hit = next(r for r in results if r.reason == "hit")
        self.assertLessEqual(float(np.hypot(hit.x - self.truth[0], hit.y - self.truth[1])), 10.0)
        self.assertGreater(float(hit.confidence), 0.55)
        self.assertEqual(hit.region, "under")

    def test_stays_on_surface_when_surface_matches(self):
        locator = self.make_locator()
        for _ in range(3):
            result = locator.locate(self.frame(0))
            self.assertEqual(result.reason, "hit")
        self.assertEqual(locator.region.id, "test")
        self.assertEqual(result.region, "test")

    def test_switches_when_entering_the_other_layer(self):
        """走进地下：跟踪丢失 → 重定位 → 比较贴图 → 切层，期间不得发出错位置。"""
        locator = self.make_locator()
        for _ in range(2):
            self.assertEqual(locator.locate(self.frame(0)).reason, "hit")
        self.assertEqual(locator.region.id, "test")
        hits_after = []
        for _ in range(10):
            result = locator.locate(self.frame(1))
            if result.reason == "hit":
                hits_after.append(result)
                break
        self.assertTrue(hits_after, "切层后一直没命中")
        self.assertEqual(locator.region.id, "under")
        final = hits_after[0]
        self.assertLessEqual(float(np.hypot(final.x - self.truth[0], final.y - self.truth[1])), 10.0)


class TemplateTest(unittest.TestCase):
    def test_template_sizes_match_spec(self):
        # docs/localization.md §4.1：tpl = span·2^z / k0
        self.assertEqual(template_px(360.0, -5), 15)
        self.assertEqual(template_px(360.0, -4), 30)
        self.assertEqual(template_px(360.0, -1), 240)
        self.assertEqual(template_px(120.0, -1), 80)

    def test_resize_preserves_mean(self):
        img = np.random.default_rng(0).normal(120, 30, (218, 218)).astype(np.float32)
        small = resize_for_match(img, 15, 15)
        self.assertEqual(small.shape, (15, 15))
        self.assertLess(abs(float(small.mean()) - float(img.mean())), 8.0)


if __name__ == "__main__":
    unittest.main()


class NoMinimapGateTest(unittest.TestCase):
    """打开大地图/菜单时 ROI 圆心没有玩家箭头 → 不算小地图帧，不能拿大图去配图。"""

    def test_big_map_frame_returns_no_minimap(self):
        region = make_region()
        provider = ProceduralTileProvider({"test": region})
        cfg = LocateCfg(span_table_m=[360.0], rotation_check="assume_fixed", use_ui_mask=True)
        loc = Locator(region, provider, make_profile(), cfg)
        img = np.full((218, 218, 3), 120, np.uint8)
        img[40:180, 40:180] = (200, 180, 90)          # 有纹理但不是青色箭头
        r = loc.locate(img)
        self.assertEqual(r.reason, "no_minimap")
        self.assertIsNone(r.x)
