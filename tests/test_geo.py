import unittest

import numpy as np

from gipos.maps import geo

TEYVAT = geo.Canvas(center=(3568.0, 6969.0), size=(30370.0, 26624.0), tiles_offset=(-17408.0, -10240.0))


class GeoTest(unittest.TestCase):
    def test_meters_per_px_table(self):
        # docs/geo.md §3.3
        self.assertAlmostEqual(geo.meters_per_px(0), 0.7489, places=4)
        self.assertAlmostEqual(geo.meters_per_px(-1), 1.4978, places=3)
        self.assertAlmostEqual(geo.meters_per_px(-2), 2.9956, places=3)
        self.assertAlmostEqual(geo.meters_per_px(-3), 5.9912, places=3)
        self.assertAlmostEqual(geo.meters_per_px(-4), 11.9824, places=3)

    def test_canvas_width_by_zoom(self):
        for z, width in ((-4, 1898), (-3, 3796), (-2, 7592), (-1, 15185), (0, 30370)):
            seen = TEYVAT.size[0] / 2 ** abs(z)
            self.assertLessEqual(abs(seen - width), 1.0, msg=f"z={z}")

    def test_roundtrip_is_stable(self):
        rng = np.random.default_rng(7)
        for z in (-4, -3, -2, -1, 0):
            xs = rng.uniform(-15000, 7000, 200)
            ys = rng.uniform(-7000, 12000, 200)
            for x, y in zip(xs, ys):
                px, py = geo.frame_to_px(x, y, TEYVAT, z)
                x2, y2 = geo.px_to_frame(px, py, TEYVAT, z)
                self.assertLessEqual(abs(x2 - x), 0.5)
                self.assertLessEqual(abs(y2 - y), 0.5)

    def test_canvas_bbox_uses_tiles_offset(self):
        # v3 源 bounds 用 `-o+h-1e4 .. c-o+h+1e4` → 瓦片层覆盖 px ∈ [tilesOffset, tilesOffset+size]
        # （旧结论 G5「tilesOffset 不参与」是错的：teyvat tilesOffset=(-17408,-10240)，
        #   忽略它会让 bbox 偏东 13.8 km、西侧区域不在搜索范围）
        (x0, y0), (x1, y1) = geo.canvas_bbox_frame(TEYVAT)
        self.assertAlmostEqual(x0, (-17408.0 - 3568.0) * 0.7489, delta=0.5)
        self.assertAlmostEqual(x1, (30370.0 - 17408.0 - 3568.0) * 0.7489, delta=0.5)
        self.assertAlmostEqual(y0, (6969.0 - (26624.0 - 10240.0)) * 0.7489, delta=0.5)
        self.assertAlmostEqual(y1, (6969.0 + 10240.0) * 0.7489, delta=0.5)

    def test_tile_index_is_anchored_at_latlng_zero(self):
        # tile = floor(canvas/256)，与 tilesOffset 无关
        self.assertEqual(geo.tile_of_canvas(0, 0, TEYVAT), (0, 0))
        self.assertEqual(geo.tile_of_canvas(255.9, 256.0, TEYVAT), (0, 1))
        self.assertEqual(geo.tile_of_canvas(15185, 13312, TEYVAT), (59, 52))

    def test_canvas_origin_matches_tiles_offset(self):
        # 瓦片网格原点 (0,0) 应落在画布 tilesOffset 处
        px, py = geo.frame_to_px(*geo.px_to_frame(-17408.0, -10240.0, TEYVAT, 0), TEYVAT, 0)
        self.assertAlmostEqual(px, -17408.0, places=6)
        self.assertAlmostEqual(py, -10240.0, places=6)

    def test_latlng_roundtrip(self):
        lat, lng = 1234.5, -678.0
        px, py = geo.canvas_from_latlng(lat, lng, TEYVAT, 0)
        lat2, lng2 = geo.latlng_from_canvas(px, py, TEYVAT, 0)
        self.assertAlmostEqual(lat2, lat, places=9)
        self.assertAlmostEqual(lng2, lng, places=9)

    def test_y_axis_points_north(self):
        # 屏幕 y 向下，frame y 向上：画布 y 增大 → frame y 减小
        _, y_low = geo.px_to_frame(0, 0, TEYVAT, 0)
        _, y_high = geo.px_to_frame(0, 1000, TEYVAT, 0)
        self.assertGreater(y_low, y_high)

    def test_zoom_for_meters_per_px(self):
        self.assertEqual(geo.zoom_for_meters_per_px(5.0), -2)
        self.assertEqual(geo.zoom_for_meters_per_px(1.5), -1)


if __name__ == "__main__":
    unittest.main()
