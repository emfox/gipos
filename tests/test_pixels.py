import unittest

import numpy as np

from gipos.capture.x11 import _mask_shift, bytes_to_rgb


def pixels(*rgba):
    return b"".join(bytes(p) for p in rgba)


class MaskShiftTest(unittest.TestCase):
    def test_reports_bit_width_not_mask(self):
        self.assertEqual(_mask_shift(0xFF0000), (16, 8))
        self.assertEqual(_mask_shift(0x00FF00), (8, 8))
        self.assertEqual(_mask_shift(0x0000FF), (0, 8))
        self.assertEqual(_mask_shift(0xFC00), (10, 6))
        self.assertEqual(_mask_shift(0x1F), (0, 5))
        self.assertEqual(_mask_shift(0), (0, 0))


class BytesToRgbTest(unittest.TestCase):
    def test_32bpp_lsb(self):
        raw = pixels((0x00, 0x00, 0xFF, 0x00), (0xFF, 0xFF, 0xFF, 0x00))  # 红, 白
        image = bytes_to_rgb(raw, 2, 1, 8, 32, 0, 0xFF0000, 0x00FF00, 0x0000FF)
        self.assertEqual(image.shape, (1, 2, 3))
        self.assertEqual(image[0, 0].tolist(), [255, 0, 0])
        self.assertEqual(image[0, 1].tolist(), [255, 255, 255])

    def test_32bpp_with_padding(self):
        # bytes_per_line > width*4：右侧有填充，必须按 bpl 切行
        row = pixels((0x00, 0x00, 0xFF, 0x00)) + b"\x00" * 4
        raw = row * 2
        image = bytes_to_rgb(raw, 1, 2, 8, 32, 0, 0xFF0000, 0x00FF00, 0x0000FF)
        self.assertEqual(image[:, 0].tolist(), [[255, 0, 0], [255, 0, 0]])

    def test_24bpp_lsb(self):
        raw = pixels((0x00, 0x00, 0xFF))  # B,G,R
        image = bytes_to_rgb(raw, 1, 1, 3, 24, 0, 0xFF0000, 0x00FF00, 0x0000FF)
        self.assertEqual(image[0, 0].tolist(), [255, 0, 0])

    def test_16bpp_565(self):
        value = (31 << 11) | (63 << 5) | 31  # 白
        raw = value.to_bytes(2, "little")
        image = bytes_to_rgb(raw, 1, 1, 2, 16, 0, 0xF800, 0x07E0, 0x001F)
        self.assertGreaterEqual(int(image[0, 0].min()), 248)

    def test_rejects_unknown_depth(self):
        from gipos.core.errors import CaptureFatal

        with self.assertRaises(CaptureFatal):
            bytes_to_rgb(b"", 1, 1, 4, 8, 0, 0, 0, 0)


if __name__ == "__main__":
    unittest.main()
