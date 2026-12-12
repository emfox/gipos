import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from gipos.capture.dir import DirProvider
from gipos.capture.synthetic import SyntheticProvider, SyntheticStep, render
from gipos.core.errors import CaptureError
from gipos.core.png import write_png
from gipos.profile.store import Profile, Roi


def make_profile(side: int = 128, **over) -> Profile:
    base = dict(
        id=f"replay-{side}",
        roi=Roi(0, 0, side, side),
        client_size=(side, side),
        rotation_mode="fixed",
        diameter_px=side,
        epoch_at_creation="2026-11",
    )
    base.update(over)
    return Profile(**base)


def build_replay(dirpath: Path, frames: int = 3, side: int = 128, roi=None) -> None:
    for i in range(frames):
        image = render(float(i * 40), 0.0, diameter_px=side, span_m=360.0, seed=i)
        write_png(dirpath / f"{i + 1:04d}.png", image)
    manifest = {
        "fps": 0.0,
        "roi": list(roi or [0, 0, side, side]),
        "profile": f"replay-{side}",
        "region": "teyvat",
        "resolution": [side, side],
        "expect": [{"frame": 1, "x": 0.0, "y": 0.0, "tol_m": 10}],
    }
    (dirpath / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


class DirProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_replays_all_frames_in_order(self):
        build_replay(self.dir, frames=3)
        provider = DirProvider(self.dir, fps=0.0)
        provider.open(make_profile())
        frames = list(provider.frames())
        provider.close()
        self.assertEqual(len(frames), 3)
        self.assertEqual([f.meta["index"] for f in frames], [1, 2, 3])
        names = [f.meta["source_path"] for f in frames]
        self.assertEqual(names, ["0001.png", "0002.png", "0003.png"])

    def test_frame_size_matches_profile(self):
        build_replay(self.dir, frames=2, side=128)
        provider = DirProvider(self.dir, fps=0.0)
        provider.open(make_profile(128))
        first = next(provider.frames())
        provider.close()
        self.assertEqual(first.size, (128, 128))
        self.assertEqual(first.image.dtype, np.uint8)
        self.assertEqual(first.image.shape[2], 3)
        self.assertIn("capture_ms", first.meta)

    def test_manifest_roi_mismatch_is_rejected(self):
        build_replay(self.dir, frames=1, side=128, roi=[0, 0, 64, 64])
        provider = DirProvider(self.dir, fps=0.0)
        with self.assertRaises(CaptureError):
            provider.open(make_profile(128))

    def test_frame_size_mismatch_is_rejected(self):
        build_replay(self.dir, frames=1, side=128)
        write_png(self.dir / "0002.png", np.zeros((64, 64, 3), dtype=np.uint8))
        provider = DirProvider(self.dir, fps=0.0)
        provider.open(make_profile(128))
        with self.assertRaises(CaptureError):
            list(provider.frames())

    def test_empty_dir_is_fatal(self):
        from gipos.core.errors import CaptureFatal

        provider = DirProvider(self.dir, fps=0.0)
        with self.assertRaises(CaptureFatal):
            provider.open(make_profile())


class SyntheticProviderTest(unittest.TestCase):
    def test_render_is_deterministic(self):
        a = render(100.0, -50.0, diameter_px=96, span_m=360.0, seed=3)
        b = render(100.0, -50.0, diameter_px=96, span_m=360.0, seed=3)
        self.assertTrue(np.array_equal(a, b))

    def test_render_changes_with_position(self):
        a = render(0.0, 0.0, diameter_px=96, span_m=360.0)
        b = render(200.0, 0.0, diameter_px=96, span_m=360.0)
        self.assertGreater(int(np.abs(a.astype(int) - b.astype(int)).mean()), 1)

    def test_provider_emits_truth_in_meta(self):
        provider = SyntheticProvider([SyntheticStep(10.0, 20.0), SyntheticStep(30.0, 40.0)], fps=0.0)
        provider.open(make_profile(96))
        frames = list(provider.frames())
        provider.close()
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].meta["truth"], (10.0, 20.0))
        self.assertEqual(frames[1].meta["truth"], (30.0, 40.0))

    def test_overlays_change_image(self):
        base = render(0.0, 0.0, diameter_px=96)
        arrow = render(0.0, 0.0, diameter_px=96, overlay="arrow")
        self.assertFalse(np.array_equal(base, arrow))


if __name__ == "__main__":
    unittest.main()
