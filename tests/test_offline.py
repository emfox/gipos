"""离线底图包：目录布局、缺瓦片、与定位链路串起来。"""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from gipos.core.config import LocateCfg
from gipos.core.errors import MapError
from gipos.maps.offline import OfflineTileProvider
from gipos.maps.procedural import RenderSpec, minimap_mask, render_minimap, render_tile
from gipos.maps.regions import Region
from gipos.profile.store import Profile, Roi
from gipos.core.png import write_png

SIZE = 8000.0


def make_region() -> Region:
    k0 = 0.7489
    return Region(
        id="test", site_key="test", code="test", extend=None,
        center=(0.0, 0.0), size=(SIZE, SIZE), tiles_offset=(0.0, 0.0),
        bbox=((0.0, -SIZE * k0), (SIZE * k0, 0.0)), bbox_source="size",
        span_candidates=(360.0,),
    )


def make_profile(side: int = 218) -> Profile:
    return Profile(id="p", roi=Roi(0, 0, side, side), client_size=(side, side),
                   rotation_mode="fixed", diameter_px=side)


class OfflinePackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "pack"
        self.region = make_region()

    def tearDown(self):
        self.tmp.cleanup()

    def write_tiles(self, z: int, coords):
        for tx, ty in coords:
            path = self.root / self.region.id / f"z{z}" / f"{tx}_{ty}"
            path.parent.mkdir(parents=True, exist_ok=True)
            write_png(path, render_tile(self.region, z, tx, ty))

    def test_reads_tiles_from_pack(self):
        self.write_tiles(0, [(1, 1)])
        provider = OfflineTileProvider({self.region.id: self.region}, self.root, level_offset=13)
        image = provider.tile_blocking(self.region.id, 0, 1, 1)
        self.assertEqual(image.shape, (256, 256, 3))
        self.assertEqual(provider.describe()["provider"], "offline-pack")
        provider.close()

    def test_missing_tile_is_an_error_not_a_crash(self):
        self.root.mkdir(parents=True)
        provider = OfflineTileProvider({self.region.id: self.region}, self.root, level_offset=13)
        with self.assertRaises(MapError):
            provider.tile_blocking(self.region.id, 0, 9, 9)
        provider.close()

    def test_missing_root(self):
        with self.assertRaises(MapError):
            OfflineTileProvider({self.region.id: self.region}, self.root / "nope")

    def test_locator_works_from_pack(self):
        """把 z=-5 需要的那一层瓦片写进包，定位应能命中已知坐标。"""
        from gipos.locate.engine import Locator

        # 画布 z=-5 来自 native z=-3 的瓦片
        native = -3
        # 覆盖整个 8000 m 区域需要的瓦片范围
        self.write_tiles(native, [(tx, ty) for tx in range(0, 8) for ty in range(0, 8)])
        # 精层窗口会读 z=-1，也写一份
        self.write_tiles(-1, [(tx, ty) for tx in range(0, 32) for ty in range(0, 32)])

        provider = OfflineTileProvider({self.region.id: self.region}, self.root, level_offset=13)
        cfg = LocateCfg(span_table_m=[360.0], z_sweep=-5, z_fine=-1,
                        confidence_min=0.55, margin_min=0.05,
                        rotation_check="assume_fixed", drift_check_s=100.0, use_ui_mask=False)
        locator = Locator(self.region, provider, make_profile(), cfg, mask=minimap_mask(218))
        locator.prepare()
        truth = (2000.0, -1500.0)
        frame = render_minimap(truth, self.region, RenderSpec(span_m=360.0, diameter_px=218))
        result = locator.locate(frame)
        self.assertEqual(result.reason, "hit", f"conf={result.confidence:.3f}")
        self.assertLessEqual(float(np.hypot(result.x - truth[0], result.y - truth[1])), 10.0)
        provider.close()


if __name__ == "__main__":
    unittest.main()
