import threading
import time
import unittest

import numpy as np

from gipos.capture.base import Frame, RoiProvider, now
from gipos.core.config import LocateCfg
from gipos.core.position import Position
from gipos.maps.procedural import (
    ProceduralTileProvider,
    RenderSpec,
    minimap_mask,
    render_minimap,
)
from gipos.maps.regions import Region
from gipos.profile.store import Profile, Roi
from gipos.sources.genshin import GenshinSource

SIZE = 8000.0
TRUTH = (2000.0, -1500.0)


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


class FakeFrames(RoiProvider):
    """按给定图像序列产帧（不节拍、只循环）。"""

    name = "fake"

    def __init__(self, images):
        self.images = list(images)
        self._closed = False

    def open(self, profile):
        return None

    def frames(self):
        i = 0
        while not self._closed:
            image = self.images[i % len(self.images)]
            i += 1
            ts = now()
            yield Frame(ts_mono=ts[0], ts_wall=ts[1], image=image, meta={"index": i})
            time.sleep(0.01)

    def describe(self):
        return {"provider": self.name, "frames": len(self.images)}

    def close(self):
        self._closed = True


def wait_for(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class GenshinSourceTest(unittest.TestCase):
    def setUp(self):
        self.region = make_region()
        self.provider_map = ProceduralTileProvider({"test": self.region})
        self.profile = make_profile()
        self.cfg = LocateCfg(
            span_table_m=[360.0],
            z_sweep=-5,
            z_fine=-1,
            confidence_min=0.55,
            margin_min=0.05,
            rotation_check="assume_fixed",
            publish_delta_m=2.5,
            publish_interval_s=1.0,
        use_ui_mask=False)

    def build(self, images) -> tuple[GenshinSource, list[Position]]:
        source = GenshinSource(
            profile=self.profile,
            region=self.region,
            provider=FakeFrames(images),
            cfg=self.cfg,
            mask=minimap_mask(218),
            backend="auto",
        )
        # 定位内部用 provider_map 取瓦片；采集用 FakeFrames
        source._locator.provider = self.provider_map
        captured: list[Position] = []
        source.start(captured.append)
        return source, captured

    def good_frame(self, truth=TRUTH):
        return render_minimap(truth, self.region, RenderSpec(span_m=360.0, diameter_px=218))

    def test_publishes_position_for_static_minimap(self):
        source, captured = self.build([self.good_frame()])
        try:
            self.assertTrue(wait_for(lambda: any(not p.stale for p in captured)), "no position published")
            pos = next(p for p in captured if not p.stale)
            self.assertEqual(pos.source, "genshin-x11")
            self.assertEqual(pos.region, "test")
            self.assertLessEqual(float(np.hypot(pos.x - TRUTH[0], pos.y - TRUTH[1])), 10.0)
            self.assertGreater(float(pos.confidence), 0.55)
            self.assertEqual(source.state, "locating")
        finally:
            source.stop()

    def test_throttles_static_minimap(self):
        source, captured = self.build([self.good_frame()])
        try:
            self.assertTrue(wait_for(lambda: len(captured) >= 1))
            time.sleep(1.2)
            fresh = [p for p in captured if not p.stale]
            # 静止时只靠 1 s 心跳发布，不应该每帧都发
            self.assertLessEqual(len(fresh), 3)
            self.assertGreaterEqual(len(fresh), 1)
        finally:
            source.stop()

    def test_stale_is_published_once_when_signal_lost(self):
        blank = np.zeros((218, 218, 3), dtype=np.uint8)
        images = [self.good_frame()] + [blank] * 20
        source, captured = self.build(images)
        try:
            self.assertTrue(wait_for(lambda: any(not p.stale for p in captured)), "no fresh position")
            self.assertTrue(wait_for(lambda: any(p.stale for p in captured)), "no stale position")
            self.assertTrue(wait_for(lambda: source.state in ("degraded", "waiting_window")))
            stale = [p for p in captured if p.stale]
            self.assertEqual(len(stale), 1, "stale 只应发布一次")
            self.assertIsNone(stale[0].confidence)
        finally:
            source.stop()

    def test_health_reports_state_and_last_result(self):
        source, captured = self.build([self.good_frame()])
        try:
            self.assertTrue(wait_for(lambda: any(not p.stale for p in captured)))
            health = source.health()
            self.assertEqual(health["state"], "locating")
            self.assertGreater(health["hits"], 0)
            self.assertIsNotNone(health["last"])
            self.assertIn("timings", health["last"])
        finally:
            source.stop()


if __name__ == "__main__":
    unittest.main()


class GenshinSourceRegionsTest(unittest.TestCase):
    """守护进程路径必须把全部图层传给 Locator，否则换层（地表↔地下）无从发生。"""

    def test_regions_forwarded_to_locator(self):
        region = make_region()
        # Region 是 frozen dataclass：用 replace 造一个不同 id 的
        from dataclasses import replace

        other = replace(region, id="otherlayer", site_key="otherlayer", code="otherlayer")
        profile = make_profile()
        cfg = LocateCfg(span_table_m=[360.0], z_sweep=-5, z_fine=-1, rotation_check="assume_fixed",
                        use_ui_mask=False)
        source = GenshinSource(
            profile=profile,
            region=region,
            provider=FakeFrames([]),
            cfg=cfg,
            mask=minimap_mask(218),
            backend="auto",
            regions=[region, other],
        )
        ids = set(source._locator.regions)
        self.assertIn(region.id, ids)
        self.assertIn("otherlayer", ids, "换层需要完整图层列表")

    def test_without_regions_only_default(self):
        region = make_region()
        cfg = LocateCfg(span_table_m=[360.0], z_sweep=-5, z_fine=-1, rotation_check="assume_fixed",
                        use_ui_mask=False)
        source = GenshinSource(profile=make_profile(), region=region, provider=FakeFrames([]),
                               cfg=cfg, mask=minimap_mask(218), backend="auto")
        self.assertEqual(set(source._locator.regions), {region.id})
