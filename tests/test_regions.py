import json
import re
import tempfile
import unittest
from pathlib import Path

from gipos.core.errors import MapError
from gipos.maps.regions import (
    Region,
    build_regions_json,
    find_candidates,
    load_regions_json,
    parse_webapp,
    resolve_geometry,
    save_regions,
)

MINI = Path(__file__).resolve().parent.parent / "fixtures" / "mapconfig" / "webapp-mini.json"


def load_mini():
    data = json.loads(MINI.read_text(encoding="utf-8"))
    return data, parse_webapp(data)


class RegionsTest(unittest.TestCase):
    def setUp(self):
        self.data, self.regions = load_mini()
        self.by_id = {r.id: r for r in self.regions}

    def test_plugins_are_not_regions(self):
        # 实测：plugins 是 UI 元数据不是画布；只有 tiles 进 region 表
        self.assertEqual(len(self.regions), 4)
        for region in self.regions:
            self.assertNotEqual(region.site_key, "A:ONLY_UI")

    def test_entries_without_code_are_skipped(self):
        # 提瓦特-base1 只有几何、没有 code（无法取瓦片）→ 跳过
        self.assertNotIn("teyvat_detail", self.by_id)
        self.assertIn("qd0", self.by_id)

    def test_all_tile_entries_are_ingested(self):
        # 4 个有 code 的 tiles 条目；base1 无 code 被跳过
        self.assertEqual(
            {r.id for r in self.regions}, {"teyvat", "qd0", "chasm_underground", "enkanomiya"}
        )

    def test_known_aliases(self):
        self.assertIn("teyvat", self.by_id)
        self.assertIn("chasm_underground", self.by_id)
        self.assertIn("enkanomiya", self.by_id)

    def test_teyvat_geometry_from_site_config(self):
        teyvat = self.by_id["teyvat"]
        self.assertEqual(teyvat.code, "twt702")
        self.assertEqual(teyvat.center, (3568.0, 6969.0))
        self.assertEqual(teyvat.size, (30370.0, 26624.0))
        self.assertEqual(teyvat.tiles_offset, (-17408.0, -10240.0))
        self.assertTrue(teyvat.default)

    def test_extend_inherits_geometry(self):
        chasm = self.by_id["chasm_underground"]
        self.assertEqual(chasm.center, (3568.0, 6969.0))
        self.assertEqual(chasm.size, (30370.0, 26624.0))
        self.assertEqual(chasm.tiles_offset, (-17408.0, -10240.0))
        self.assertEqual(chasm.code, "cyjy")

    def test_regions_are_enabled_by_default(self):
        self.assertTrue(self.by_id["teyvat"].enabled)
        self.assertTrue(self.by_id["chasm_underground"].enabled)

    def test_region_ids_are_valid(self):
        for region in self.regions:
            self.assertRegex(region.id, r"^[a-z0-9][a-z0-9_-]{0,31}$", msg=region.site_key)

    def test_plugin_without_geometry_uses_fallback(self):
        moon = self.by_id["enkanomiya"]
        # 站点条目只给了 size，center/tilesOffset 走兜底（docs/geo.md §1.2）
        self.assertEqual(moon.size, (17408.0, 9216.0))
        self.assertEqual(moon.center, (3568.0, 6286.0))
        self.assertEqual(moon.tiles_offset, (0.0, 0.0))

    def test_bbox_contains_own_center(self):
        teyvat = self.by_id["teyvat"]
        (x0, y0), (x1, y1) = teyvat.bbox
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        self.assertTrue(teyvat.contains(cx, cy))
        self.assertFalse(teyvat.contains(x0 - 1, cy))

    def test_chasm_overlaps_teyvat(self):
        chasm = self.by_id["chasm_underground"]
        self.assertEqual(chasm.overlaps, ("teyvat",))
        self.assertTrue(chasm.cave_mask)
        self.assertIn(180.0, chasm.span_candidates)

    def test_find_candidates_order(self):
        teyvat = self.by_id["teyvat"]
        (x0, y0), (x1, y1) = teyvat.bbox
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        picked = find_candidates(self.regions, cx, cy, confirmed="chasm_underground", limit=3)
        self.assertEqual(picked[0].id, "chasm_underground")
        ids = {r.id for r in picked}
        self.assertIn("teyvat", ids)
        self.assertLessEqual(len(picked), 3)

    def test_disabled_regions_are_not_candidates(self):
        from gipos.maps.regions import Region

        disabled = Region.from_json({**self.by_id["teyvat"].to_json(), "id": "off", "enabled": False})
        picked = find_candidates([disabled, *self.regions], 0.0, 0.0, confirmed=None, limit=10)
        self.assertNotIn("off", {r.id for r in picked})

    def test_roundtrip_through_json(self):
        table = build_regions_json(self.regions, epoch="2026-11", site={"config_url": "x"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "regions.json"
            save_regions(path, table)
            data, loaded = load_regions_json(path)
            self.assertEqual(data["epoch"], "2026-11")
            self.assertEqual(len(loaded), len(self.regions))
            original = {r.id: r for r in self.regions}
            for region in loaded:
                self.assertEqual(region.bbox, original[region.id].bbox)
                self.assertEqual(region.center, original[region.id].center)

    def test_missing_extend_target(self):
        data = json.loads(MINI.read_text(encoding="utf-8"))
        data["tiles"]["A:LY:CENGYAN_UG"]["extend"] = "不存在的基座"
        with self.assertRaises(MapError):
            parse_webapp(data)

    def test_extend_cycle_is_detected(self):
        data = json.loads(MINI.read_text(encoding="utf-8"))
        data["tiles"]["a"] = {"code": "a", "extend": "b"}
        data["tiles"]["b"] = {"code": "b", "extend": "a"}
        with self.assertRaises(MapError):
            parse_webapp(data)

    def test_region_rejects_unknown_shape(self):
        with self.assertRaises((KeyError, TypeError)):
            Region.from_json({"id": "x"})


if __name__ == "__main__":
    unittest.main()
