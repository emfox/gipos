import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from gipos.core.png import write_png
from gipos.maps.build import build_geo, epoch_of, probe_region
from gipos.maps.regions import Region, parse_webapp

MINI = Path(__file__).resolve().parent.parent / "fixtures" / "mapconfig" / "webapp-mini.json"


def png_bytes(size: int = 256) -> bytes:
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = (30, 120, 200)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
        path = Path(fh.name)
    try:
        write_png(path, image)
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


class _Resp:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """只让指定 code 的成功，其余 404。"""

    def __init__(self, ok_code: str):
        self.ok_code = ok_code
        self.calls: list[str] = []

    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        self.calls.append(url)
        if f"tiles_{self.ok_code}/" in url:
            return _Resp(png_bytes())
        return _Resp(b"", status=404)


class ProbeTest(unittest.TestCase):
    def test_probe_region_marks_enabled(self):
        regions = parse_webapp(json.loads(MINI.read_text(encoding="utf-8")))
        teyvat = next(r for r in regions if r.id == "teyvat")
        enabled, zoom_range, zooms = probe_region(
            teyvat, "http://x/tiles_{code}/{level}/{x}_{y}.{ext}", 13, opener=FakeOpener("twt702")
        )
        self.assertTrue(enabled)
        self.assertEqual(zooms, [-3, -2, -1, 0])
        self.assertEqual(zoom_range, (-3, 0))

    def test_probe_region_disabled_when_all_404(self):
        regions = parse_webapp(json.loads(MINI.read_text(encoding="utf-8")))
        teyvat = next(r for r in regions if r.id == "teyvat")
        enabled, _, zooms = probe_region(
            teyvat, "http://x/tiles_{code}/{level}/{x}_{y}.{ext}", 13, opener=FakeOpener("none")
        )
        self.assertFalse(enabled)
        self.assertEqual(zooms, [])

    def test_probe_samples_bbox_and_maps_levels(self):
        regions = parse_webapp(json.loads(MINI.read_text(encoding="utf-8")))
        teyvat = next(r for r in regions if r.id == "teyvat")
        opener = FakeOpener("twt702")
        probe_region(teyvat, "http://x/tiles_{code}/{level}/{x}_{y}.{ext}", 13, opener=opener)
        urls = opener.calls
        self.assertEqual(len(urls), 4, "每个 zoom 命中一块就停")
        levels = sorted(int(url.split("/")[-2].split("_")[0]) if False else int(url.split("/")[-2]) for url in urls)
        self.assertEqual(levels, [10, 11, 12, 13])
        self.assertTrue(all("tiles_twt702/" in url for url in urls), urls)


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(MINI.read_text(encoding="utf-8"))

    def test_epoch_is_stable_and_short(self):
        first = epoch_of(self.data)
        second = epoch_of(json.loads(MINI.read_text(encoding="utf-8")))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 8)

    def test_build_without_probe_keeps_enabled(self):
        result = build_geo(
            self.data,
            config_url="http://x/webapp.json",
            tile_template="http://x/tiles_{code}/{level}/{x}_{y}.{ext}",
            level_offset=13,
            probe=False,
        )
        self.assertEqual(len(result.regions), 4)
        self.assertTrue(all(r.enabled for r in result.regions))
        geo = result.geo
        self.assertEqual(geo["frame"], "genshin-map")
        self.assertAlmostEqual(geo["k0_m_per_px"], 0.7489, places=4)
        self.assertEqual(geo["zoom"]["z_min_for_10m"], -2)
        table = result.regions_table
        self.assertEqual(table["epoch"], geo["epoch"])
        self.assertIn("regions", table)
        self.assertEqual(len(table["regions"]), 4)

    def test_build_with_probe_disables_missing(self):
        result = build_geo(
            self.data,
            config_url="http://x/webapp.json",
            tile_template="http://x/tiles_{code}/{level}/{x}_{y}.{ext}",
            level_offset=13,
            probe=True,
            opener=FakeOpener("twt702"),
        )
        by_id = {r.id: r for r in result.regions}
        self.assertTrue(by_id["teyvat"].enabled)
        self.assertFalse(by_id["chasm_underground"].enabled)
        self.assertEqual(result.probe["teyvat"]["zooms_ok"], [-3, -2, -1, 0])

    def test_region_table_json_roundtrip(self):
        from gipos.maps.regions import load_regions_json, save_regions

        result = build_geo(
            self.data,
            config_url="http://x/webapp.json",
            tile_template="http://x/tiles_{code}/{level}/{x}_{y}.{ext}",
            level_offset=13,
            probe=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "regions.json"
            save_regions(path, result.regions_table)
            data, regions = load_regions_json(path)
            self.assertEqual(data["epoch"], result.geo["epoch"])
            self.assertEqual({r.id for r in regions}, {r.id for r in result.regions})
            self.assertTrue(all("zooms_ok" in item for item in data["regions"]))


if __name__ == "__main__":
    unittest.main()
