import unittest

import numpy as np

from gipos.core.errors import MapError
from gipos.maps.match import (
    describe_backends,
    ncc_map,
    ncc_map_multi,
    ncc_map_numpy,
    opencv_available,
    peak,
    resolve_backend,
    to_gray_float,
    top_k,
)


def canvas(seed: int = 0, h: int = 200, w: int = 240) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.normal(120, 35, (h // 8, w // 8)).astype(np.float32)
    img = np.repeat(np.repeat(base, 8, axis=0), 8, axis=1)[:h, :w]
    return img.astype(np.float32)


class NccTest(unittest.TestCase):
    def setUp(self):
        self.img = canvas()
        self.tpl = self.img[37:77, 53:103].copy()

    def test_peak_is_exact_for_perfect_slice(self):
        score = ncc_map_numpy(self.img, self.tpl)
        value, (y, x) = peak(score)
        self.assertEqual((y, x), (37, 53))
        self.assertAlmostEqual(value, 1.0, places=4)

    def test_shape_and_dtype(self):
        score = ncc_map_numpy(self.img, self.tpl)
        self.assertEqual(score.shape, (self.img.shape[0] - 40 + 1, self.img.shape[1] - 50 + 1))
        self.assertEqual(score.dtype, np.float32)

    def test_rgb_input_is_converted(self):
        rgb = np.stack([self.img, self.img, self.img], axis=2)
        score = ncc_map_numpy(rgb, self.tpl)
        self.assertEqual(peak(score)[1], (37, 53))

    def test_mask_keeps_peak(self):
        mask = np.zeros_like(self.tpl, dtype=np.uint8)
        mask[:, :25] = 255  # 只用左半列匹配
        score = ncc_map_numpy(self.img, self.tpl, mask=mask)
        value, (y, x) = peak(score)
        self.assertEqual((y, x), (37, 53))
        self.assertGreater(value, 0.99)

    def test_mask_selecting_nothing_is_an_error(self):
        with self.assertRaises(MapError):
            ncc_map_numpy(self.img, self.tpl, mask=np.zeros_like(self.tpl, dtype=np.uint8))

    def test_mask_shape_mismatch(self):
        with self.assertRaises(MapError):
            ncc_map_numpy(self.img, self.tpl, mask=np.ones((3, 3), dtype=np.uint8))

    def test_template_too_large(self):
        with self.assertRaises(MapError):
            ncc_map_numpy(self.tpl, self.img)

    def test_flat_template_does_not_blow_up(self):
        flat = np.full((32, 32), 100.0, dtype=np.float32)
        score = ncc_map_numpy(self.img, flat)
        self.assertTrue(np.isfinite(score).all())

    def test_constant_window_scores_zero(self):
        # 空白（全 0）区域没有信息量，不能因为分母趋零而变成 1.0
        blank = np.zeros((120, 160), dtype=np.float32)
        score = ncc_map_numpy(blank, self.tpl)
        self.assertEqual(float(score.max()), 0.0)

    def test_scores_bounded(self):
        score = ncc_map_numpy(self.img, self.tpl)
        self.assertGreaterEqual(float(score.min()), -1.0)
        self.assertLessEqual(float(score.max()), 1.0)

    def test_top_k_suppression(self):
        peaks = top_k(ncc_map_numpy(self.img, self.tpl), k=3, min_distance=10)
        self.assertEqual(peaks[0][1], (37, 53))
        self.assertLessEqual(len(peaks), 3)
        for i, (_, p1) in enumerate(peaks):
            for _, p2 in peaks[i + 1 :]:
                self.assertTrue(abs(p1[0] - p2[0]) > 10 or abs(p1[1] - p2[1]) > 10)


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.img = canvas(1)
        self.tpl = self.img[20:60, 30:90].copy()

    def test_auto_resolves(self):
        expected = "opencv" if opencv_available() else "numpy"
        self.assertEqual(resolve_backend("auto"), expected)
        self.assertEqual(describe_backends()["auto_resolves_to"], expected)

    def test_unknown_backend(self):
        with self.assertRaises(MapError):
            resolve_backend("cuda")

    def test_explicit_opencv_without_library(self):
        if opencv_available():
            self.skipTest("opencv is installed")
        with self.assertRaises(MapError):
            resolve_backend("opencv")

    def test_mask_forces_numpy_even_with_opencv(self):
        mask = np.ones_like(self.tpl, dtype=np.uint8) * 255
        score, used = ncc_map(self.img, self.tpl, mask=mask, backend="opencv" if opencv_available() else "numpy")
        self.assertEqual(used, "numpy")
        self.assertEqual(peak(score)[1], (20, 30))

    def test_backends_agree_on_peak(self):
        if not opencv_available():
            self.skipTest("opencv not installed")
        numpy_score = ncc_map_numpy(self.img, self.tpl)
        cv_score, used = ncc_map(self.img, self.tpl, backend="opencv")
        self.assertEqual(used, "opencv")
        self.assertEqual(peak(numpy_score)[1], peak(cv_score)[1])
        self.assertAlmostEqual(peak(numpy_score)[0], peak(cv_score)[0], places=3)


if __name__ == "__main__":
    unittest.main()


class LowTextureGateTest(unittest.TestCase):
    """低纹理门：空白窗口/空白模板不得产生虚高分数（真实数据上踩过）。"""

    def setUp(self):
        rng = np.random.default_rng(0)
        self.textured = rng.normal(128, 40, (120, 120)).astype(np.float32)
        self.blank = np.full((120, 120), 200.0, np.float32)
        self.tpl = self.textured[20:60, 20:60].copy()
        self.mask = np.ones_like(self.tpl)

    def test_blank_window_scores_zero(self):
        score, _ = ncc_map(self.blank, self.tpl, mask=self.mask, backend="numpy")
        self.assertEqual(float(score.max()), 0.0)

    def test_near_constant_window_scores_zero(self):
        rng = np.random.default_rng(1)
        nearly = np.full((120, 120), 200.0, np.float32) + rng.normal(0, 0.4, (120, 120)).astype(np.float32)
        score, _ = ncc_map(nearly, self.tpl, mask=self.mask, backend="numpy")
        self.assertLess(float(score.max()), 0.2, "近乎纯色窗口不应产生高分")

    def test_blank_template_scores_zero(self):
        score, _ = ncc_map(self.textured, np.full((40, 40), 128.0, np.float32), mask=self.mask, backend="numpy")
        self.assertEqual(float(score.max()), 0.0)

    def test_real_match_still_high(self):
        score, _ = ncc_map(self.textured, self.tpl, mask=self.mask, backend="numpy")
        self.assertGreater(float(score.max()), 0.99)
        v, (r, c) = peak(score)
        self.assertEqual((r, c), (20, 20))

    def test_multi_matches_single(self):
        score_m, _ = ncc_map_multi(self.textured, [(self.tpl, self.mask)])[0]
        score_s, _ = ncc_map(self.textured, self.tpl, mask=self.mask, backend="numpy")
        self.assertTrue(np.allclose(score_m, score_s, atol=1e-3))

    def test_multi_blank_image_scores_zero(self):
        score_m, _ = ncc_map_multi(self.blank, [(self.tpl, self.mask)])[0]
        self.assertEqual(float(score_m.max()), 0.0)
