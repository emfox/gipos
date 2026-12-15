import json
import tempfile
import unittest
from pathlib import Path

from gipos.core.errors import ProfileError
from gipos.profile.mask import coverage, geometric_mask
from gipos.profile.store import (
    Profile,
    Roi,
    check_against,
    integrity_of,
    load_profile,
    save_profile,
)


def build(**over):
    base = dict(
        id="1920x1080-borderless",
        roi=Roi(59, 15, 218, 218),
        client_size=(1920, 1080),
        window_mode="borderless",
        diameter_px=218,
        rotation_mode="fixed",
        mask_coverage=0.22,
        game_version_hint="5.3",
        epoch_at_creation="2026-11",
        self_check={"passed": True},
    )
    base.update(over)
    return Profile(**base)


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_roundtrip(self):
        profile = build()
        path = save_profile(profile, self.dir)
        loaded = load_profile(path)
        self.assertEqual(loaded.roi, profile.roi)
        self.assertEqual(loaded.client_size, (1920, 1080))
        self.assertEqual(loaded.rotation_mode, "fixed")
        self.assertTrue(loaded.self_check["passed"])

    def test_tampering_is_rejected(self):
        path = save_profile(build(), self.dir)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["capture"]["roi"]["w"] = 300  # 手改 ROI
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ProfileError) as ctx:
            load_profile(path)
        self.assertIn("integrity", str(ctx.exception))

    def test_hand_edit_without_integrity_is_rejected(self):
        path = save_profile(build(), self.dir)
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("integrity")
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ProfileError):
            load_profile(path)

    def test_integrity_covers_all_fields(self):
        data = build().to_json()
        first = integrity_of(data)
        data["minimap"]["rotation_mode"] = "follow"
        self.assertNotEqual(first, integrity_of(data))

    def test_roi_out_of_client_area(self):
        path = save_profile(build(roi=Roi(1800, 15, 218, 218)), self.dir)
        with self.assertRaises(ProfileError) as ctx:
            load_profile(path)
        self.assertIn("out of client area", str(ctx.exception))

    def test_roi_must_be_square_and_sized(self):
        with self.assertRaises(ProfileError):
            path = save_profile(build(roi=Roi(10, 10, 100, 130)), self.dir)
            load_profile(path)
        with self.assertRaises(ProfileError):
            path = save_profile(build(roi=Roi(10, 10, 64, 64)), self.dir)
            load_profile(path)

    def test_applies_to(self):
        profile = build()
        self.assertTrue(profile.applies_to((1920, 1080)))
        self.assertFalse(profile.applies_to((2560, 1080)))

    def test_check_against_client_size(self):
        profile = build()
        check_against(profile, (1920, 1080), "2026-11")
        with self.assertRaises(ProfileError):
            check_against(profile, (2560, 1080), "2026-11")

    def test_check_against_epoch(self):
        profile = build()
        with self.assertRaises(ProfileError) as ctx:
            check_against(profile, (1920, 1080), "2027-03")
        self.assertIn("epoch", str(ctx.exception))

    def test_mask_geometry(self):
        mask = geometric_mask(218, 218)
        cov = coverage(mask)
        self.assertGreater(cov, 0.05)
        self.assertLess(cov, 0.65)
        # 中心（箭头）必须被排除，四角（方形外）也被排除
        self.assertEqual(int(mask[109, 109]), 0)
        self.assertEqual(int(mask[0, 0]), 0)
        # 可用环带里应有一个保留点：0.5R 半径处
        self.assertEqual(int(mask[109, 109 + 54]), 255)

    def test_cave_mask_is_tighter(self):
        normal = coverage(geometric_mask(218, 218))
        cave = coverage(geometric_mask(218, 218, cave=True))
        self.assertGreater(cave, normal)


if __name__ == "__main__":
    unittest.main()


class UiMaskTest(unittest.TestCase):
    """小地图 UI 掩膜：只挖箭头/图标/文字，保留整圆地图内容（真机反馈后的实现）。"""

    def _frame(self):
        import numpy as np

        h = w = 120
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[:, :] = (150, 160, 120)          # 地图（米色）
        img[52:68, 52:68] = (46, 209, 226)   # 中心箭头（亮青）
        img[80:95, 80:95] = (20, 20, 20)     # 图标黑实体
        img[20:26, 20:26] = (245, 245, 245)  # 白字
        return img

    def test_masks_arrow_icon_and_text(self):
        from gipos.profile.mask import ui_mask

        frame = self._frame()
        valid = ui_mask(frame, radius=0.985, dilate_px=3)
        self.assertFalse(valid[60, 60], "箭头必须被挖掉")
        self.assertFalse(valid[87, 87], "图标黑实体必须被挖掉")
        self.assertFalse(valid[23, 23], "白字必须被挖掉")
        self.assertTrue(valid[30, 90], "普通地图内容必须保留")
        self.assertTrue(valid[40, 40], "普通地图内容必须保留")

    def test_keeps_teal_buildings(self):
        """青色建筑（R≈104/G≈162/B≈167）不能被当成箭头挖掉。"""
        import numpy as np

        from gipos.profile.mask import ui_mask

        frame = self._frame()
        frame[35:50, 30:50] = (104, 162, 167)
        valid = ui_mask(frame, radius=0.985, dilate_px=2)
        self.assertTrue(bool(np.mean(valid[36:49, 31:49]) > 0.9), "青色建筑应保留")

    def test_disk_boundary_excluded(self):
        from gipos.profile.mask import ui_mask

        frame = self._frame()
        valid = ui_mask(frame, radius=0.985, dilate_px=1)
        self.assertFalse(bool(valid[0, 0]), "圆外像素应无效")


class UiMaskCleanTest(unittest.TestCase):
    """第二版语义：整圆保留、按颜色挖 UI、不做矩形化/填洞。"""

    def _frame(self):
        import numpy as np

        img = np.zeros((120, 120, 3), dtype=np.uint8)
        img[:, :] = (150, 160, 120)
        return img

    def test_arrow_is_masked(self):
        from gipos.profile.mask import ui_mask

        frame = self._frame()
        frame[52:68, 52:68] = (46, 209, 226)
        valid = ui_mask(frame)
        self.assertFalse(bool(valid[60, 60]))

    def test_map_content_is_kept(self):
        from gipos.profile.mask import ui_mask

        frame = self._frame()
        valid = ui_mask(frame)
        self.assertTrue(bool(valid[40, 40]))
        self.assertTrue(bool(valid[90, 30]))


class ArrowMaskTest(unittest.TestCase):
    """箭头：从圆心区域生长（位置固定、颜色固定、角度可变）。"""

    def _frame(self, arrow=True):
        import numpy as np

        img = np.zeros((120, 120, 3), np.uint8)
        img[:, :] = (150, 160, 120)
        if arrow:
            img[50:70, 50:70] = (0, 207, 255)
        return img

    def test_grows_arrow_from_center(self):
        from gipos.profile.mask import arrow_mask

        m = arrow_mask(self._frame())
        self.assertTrue(bool(m[60, 60]), "圆心必须在掩膜内")
        self.assertGreater(int(m.sum()), 200, "应覆盖整块箭头")
        self.assertFalse(bool(m[10, 10]), "远处不应被误挖")

    def test_empty_when_center_not_cyan(self):
        from gipos.profile.mask import arrow_mask

        self.assertEqual(int(arrow_mask(self._frame(arrow=False)).sum()), 0)

    def test_teal_building_not_grown(self):
        import numpy as np

        from gipos.profile.mask import arrow_mask

        f = self._frame()
        f[20:40, 20:40] = (104, 162, 167)   # 青色建筑
        m = arrow_mask(f)
        self.assertFalse(bool(m[30, 30]), "青色建筑不能被当成箭头")


class ArrowHeadingTest(unittest.TestCase):
    """玩家箭头朝向：合成箭头旋转 θ° 后应能还原（±3°）。"""

    def _arrow(self, theta: float):
        from PIL import Image, ImageDraw
        import numpy as np

        img = np.zeros((120, 120, 3), np.uint8)
        img[:, :] = (150, 160, 120)
        pts = [(60, 35), (80, 85), (60, 74), (40, 85)]   # 朝上的箭头（带尾缺口）
        m = Image.new("L", (120, 120), 0)
        ImageDraw.Draw(m).polygon(pts, fill=255)
        mm = np.array(m.rotate(-theta))                   # PIL 逆时针 → -theta 顺时针
        img[mm > 128] = (0, 207, 255)
        return img

    def test_heading_roundtrip(self):
        from gipos.profile.mask import arrow_heading

        for theta in (0, 45, 90, 180, 270, 340):
            got = arrow_heading(self._arrow(theta))
            self.assertIsNotNone(got, f"theta={theta} 应有朝向")
            diff = abs((got - theta + 180) % 360 - 180)
            self.assertLessEqual(diff, 3.0, f"theta={theta} got={got}")

    def test_no_arrow_returns_none(self):
        from gipos.profile.mask import arrow_heading
        import numpy as np

        img = np.zeros((120, 120, 3), np.uint8)
        img[:, :] = (150, 160, 120)
        self.assertIsNone(arrow_heading(img))
