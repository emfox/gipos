import tempfile
import unittest
from pathlib import Path

import numpy as np

from gipos.core.png import PNGError, read_png, write_png


class PngTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip(self):
        image = np.zeros((17, 23, 3), dtype=np.uint8)
        image[:, :, 0] = np.arange(23, dtype=np.uint8)[None, :] * 10
        image[:, :, 1] = np.arange(17, dtype=np.uint8)[:, None] * 5
        image[:, :, 2] = 200
        path = self.dir / "x.png"
        write_png(path, image)
        back = read_png(path)
        self.assertTrue(np.array_equal(back, image))

    def test_solid_colors_survive_filters(self):
        image = np.full((64, 64, 3), 128, dtype=np.uint8)
        image[10:20, 10:20] = (255, 0, 0)
        path = self.dir / "solid.png"
        write_png(path, image)
        self.assertTrue(np.array_equal(read_png(path), image))

    def test_rejects_non_png(self):
        path = self.dir / "fake.png"
        path.write_text("not a png")
        with self.assertRaises(PNGError):
            read_png(path)

    def test_rejects_wrong_shape(self):
        with self.assertRaises(PNGError):
            write_png(self.dir / "bad.png", np.zeros((4, 4), dtype=np.uint8))


if __name__ == "__main__":
    unittest.main()
