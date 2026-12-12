"""真实站点数据的端到端校验（默认跳过；`GIPOS_NETWORK=1` 才跑）。

验证的是几何与匹配链路本身：从真实瓦片拼一张 z=−1 窗口当作"小地图"，
再让 locator 去找它——真值就是窗口中心。不需要游戏，也不需要真截图。
"""

import os
import unittest

import numpy as np

from gipos.core.config import LocateCfg
from gipos.locate.engine import Locator
from gipos.maps.build import fetch_webapp
from gipos.maps.canvas import build_window
from gipos.maps.regions import parse_webapp
from gipos.maps.tiles import TileProvider
from gipos.profile.store import Profile, Roi

NETWORK = os.environ.get("GIPOS_NETWORK") == "1"


@unittest.skipUnless(NETWORK, "needs network (set GIPOS_NETWORK=1)")
class RealTilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = fetch_webapp("https://assets.yuanshen.site/webapp.json")
        regions = parse_webapp(data)
        cls.region = next(r for r in regions if r.id == "teyvat")
        cls.provider = TileProvider(
            regions={r.id: r for r in regions},
            tile_url_template="https://assets.yuanshen.site/tiles_{code}/{level}/{x}_{y}.{ext}",
            level_offset=13,
            cache_dir=os.environ.get("GIPOS_TILE_CACHE", "var/tiles"),
            epoch=str(data.get("_raw_sha256", "live"))[:8],
            timeout=15.0,
        )

    @classmethod
    def tearDownClass(cls):
        cls.provider.close()

    def test_coarse_canvas_builds_from_live_tiles(self):
        from gipos.maps.canvas import build_canvas

        canvas = build_canvas(self.region, self.provider, -5, timeout=20.0)
        # 真实站点的 bbox 含大片海面/未开放区，404 是正常的空块（不是失败）
        self.assertGreater(canvas.tiles_ok, 10)
        self.assertGreaterEqual(canvas.coverage, 0.1)
        self.assertEqual(canvas.z, -5)

    def test_never_reports_a_wrong_position(self):
        """真实数据上的硬约束：**要么正确（≤10 m），要么拒答；不许错位**。"""
        from gipos.maps.canvas import build_canvas
        from gipos.profile.mask import geometric_mask

        cfg = LocateCfg(
            span_table_m=[360.0], z_sweep=-5, z_fine=-1,
            confidence_min=0.55, margin_min=0.05, rotation_check="assume_fixed",
        )
        canvas = build_canvas(self.region, self.provider, -5, timeout=20.0)
        points = self._textured_points(canvas, n=5)
        self.assertTrue(points, "no textured point found on canvas")

        profile = Profile(
            id="live-240", roi=Roi(0, 0, 240, 240), client_size=(240, 240),
            rotation_mode="fixed", diameter_px=240,
        )
        hits = 0
        rows = []
        for fx, fy in points:
            locator = Locator(self.region, self.provider, profile, cfg, mask=geometric_mask(240, 240))
            locator.prepare()
            window = build_window(self.region, self.provider, -1, (fx, fy), 160, timeout=20.0)
            if window.tiles_ok == 0:
                continue
            tx, ty = self.region.frame_to_px(fx, fy, -1)
            cx = int(round(tx - window.origin_px[0]))
            cy = int(round(ty - window.origin_px[1]))
            center = window.image[cy - 120 : cy + 120, cx - 120 : cx + 120]
            if center.shape != (240, 240) or float(center.std()) < 10.0:
                continue
            fake_minimap = np.repeat(center[:, :, None], 3, axis=2).astype(np.uint8)
            # 跳变豁免：直接把 locator 的内部"上一位"设成真值附近，模拟"本来就在这里"
            result = locator.locate(fake_minimap)
            if result.reason == "jump":
                result = locator.locate(fake_minimap)
            rows.append((round(fx, 0), round(fy, 0), result.reason, round(result.confidence, 3),
                         None if result.x is None else round(float(np.hypot(result.x - fx, result.y - fy)), 1)))
            if result.reason == "hit":
                hits += 1
                self.assertLessEqual(float(np.hypot(result.x - fx, result.y - fy)), 10.0,
                                     f"wrong position at {fx:.0f},{fy:.0f}: {result.x:.0f},{result.y:.0f}")
        print("live rows (x, y, reason, conf, err_m):", rows)
        # 契约：命中必须准（≤10 m），拒答允许（重复纹理/占位图判不了）；至少命中一个
        self.assertGreaterEqual(hits, 1, f"locator never hit on real tiles: {rows}")
        allowed = {"hit", "low_conf", "ambiguous", "no_texture", "no_match", "jump"}
        for row in rows:
            self.assertIn(row[2], allowed, row)

    def _textured_points(self, canvas, n: int = 5):
        img, valid = canvas.image, canvas.valid
        k = 15
        scored = []
        for row in range(k, img.shape[0] - k, 9):
            for col in range(k, img.shape[1] - k, 9):
                if not valid[row - k : row + k, col - k : col + k].all():
                    continue
                patch = img[row - k : row + k, col - k : col + k]
                grad = float(np.abs(np.diff(patch, axis=1)).mean() + np.abs(np.diff(patch, axis=0)).mean())
                scored.append((grad, row, col))
        scored.sort(reverse=True)
        picked = []
        for std, row, col in scored[: max(n * 10, 40)]:
            if any(abs(row - r) < 40 and abs(col - c) < 40 for r, c in [(p[1], p[2]) for p in picked]):
                continue
            picked.append((std, row, col))
            if len(picked) >= n:
                break
        return [canvas.frame_at(row, col, self.region) for _, row, col in picked]

    def _best_textured_point(self, canvas):
        """在粗层画布上找纹理最强的位置（避开水面），返回 frame 坐标。"""
        img = canvas.image
        valid = canvas.valid
        k = 15
        best = None
        for row in range(k, img.shape[0] - k, 7):
            for col in range(k, img.shape[1] - k, 7):
                patch = img[row - k : row + k, col - k : col + k]
                if not valid[row - k : row + k, col - k : col + k].all():
                    continue
                std = float(patch.std())
                if best is None or std > best[0]:
                    best = (std, row, col)
        if best is None:
            return None
        _, row, col = best
        return canvas.frame_at(row, col, self.region)


if __name__ == "__main__":
    unittest.main()
