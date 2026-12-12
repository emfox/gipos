import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gipos.adapters.cli import CliAdapter
from gipos.bus.http import HttpBus
from gipos.bus.inproc import InprocBus
from gipos.cli import main
from gipos.sources.manual import ManualSource
from tests.support import build_replay


def repo_fixtures() -> Path:
    return Path(__file__).resolve().parent.parent / "fixtures"


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # 隔离 X：让"采集不可用"成为确定性结果，不去碰开发者的桌面
        self.old_display = os.environ.get("DISPLAY")
        os.environ["DISPLAY"] = ":98"
        self.replay = self.root / "replay"
        self.replay.mkdir()
        build_replay(self.replay, frames=2, side=128)
        self.profiles = self.root / "profiles"
        self.config = self.root / "config.toml"
        self.config.write_text(
            "\n".join(
                [
                    "[profile]",
                    f'dir = "{self.profiles}"',
                    "[capture.dir]",
                    f'path = "{self.replay}"',
                    "fps = 0.0",
                    "[capture.x11]",
                    'window_hint_regex = "(?i)xclock"',
                ]
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()
        if self.old_display is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = self.old_display

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--config", str(self.config), *argv])
        return code, buf.getvalue()

    def test_calibrate_from_dir(self):
        code, out = self.run_cli("calibrate", "--provider", "dir", "--rotation", "fixed")
        self.assertEqual(code, 0, out)
        self.assertIn("passed  : True", out)
        self.assertTrue(list(self.profiles.glob("*.json")))

    def test_calibrate_reports_unfixed_rotation(self):
        code, out = self.run_cli("calibrate", "--provider", "dir", "--rotation", "unknown")
        self.assertEqual(code, 3, out)
        self.assertIn("小地图锁定", out)

    def test_status_is_json_and_lists_profile(self):
        self.run_cli("calibrate", "--provider", "dir", "--rotation", "fixed")
        code, out = self.run_cli("--json", "status")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["profiles"][0]["ok"])
        self.assertIn("config", data)

    def test_probe_with_dir(self):
        self.run_cli("calibrate", "--provider", "dir", "--rotation", "fixed")
        code, out = self.run_cli("probe", "--provider", "dir", "--frames", "2")
        self.assertEqual(code, 0, out)
        self.assertIn("capture OK", out)

    def test_bad_config_key_exit_code(self):
        self.config.write_text("[locate]\nconfidence_mni = 0.1\n", encoding="utf-8")
        code, _ = self.run_cli("status")
        self.assertEqual(code, 2)


class GenshinSourceCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = self.root / "config.toml"
        self.config.write_text(
            "\n".join([
                "[profile]",
                f'dir = "{self.root / "profiles"}"',
                f'active = "missing"',
                "[map.yuanshen-tiles]",
                f'geo_dir = "{self.root / "geo"}"',
                f'cache_dir = "{self.root / "tiles"}"',
                "[bus.http]",
                "bind = \"127.0.0.1:18799\"",
                "[capture.x11]",
                'window_hint_regex = "(?i)xclock"',
            ]),
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            code = main(["--config", str(self.config), *argv])
        return code

    def test_missing_regions_table_is_a_config_error(self):
        # 没有 profile → E_PROFILE(3)；先建一个最小 profile 再验 regions 缺失 → E_CONFIG(2)
        self.assertEqual(self.run_cli("run", "--source", "genshin-x11"), 3)
        import json

        profile_dir = self.root / "profiles"
        profile_dir.mkdir(parents=True, exist_ok=True)
        from gipos.profile.store import Profile, Roi, save_profile

        save_profile(
            Profile(id="missing", roi=Roi(0, 0, 218, 218), client_size=(218, 218),
                    rotation_mode="fixed", diameter_px=218),
            profile_dir,
        )
        code = self.run_cli("run", "--source", "genshin-x11")
        self.assertEqual(code, 2, "regions.json 缺失应为 E_CONFIG")


class AdapterTest(unittest.TestCase):
    def test_adapter_follows_bus(self):
        bus = InprocBus(source_lock="manual")
        http = HttpBus(bus, bind="127.0.0.1:0")
        http.start()
        try:
            source = ManualSource(x=10.0, y=20.0, fps=20.0)
            source.start(bus.publish)
            adapter = CliAdapter(url=f"http://127.0.0.1:{http.port}", interval=0.02)
            payload = None
            for _ in range(100):
                payload = adapter.poll_once()
                if payload and not payload.get("empty"):
                    break
                import time

                time.sleep(0.02)
            self.assertIsNotNone(payload)
            line = adapter.on_position(payload)
            self.assertIn("x=", line)
            self.assertIn("conf=", line)
            source.stop()
        finally:
            http.stop()

    def test_adapter_flags_unknown_frame(self):
        adapter = CliAdapter()
        line = adapter.on_position({"frame": "mystery", "x": 1, "y": 2})
        self.assertIn("unsupported frame", line)

    def test_adapter_accepts_any_region_by_default(self):
        # regions 为空 = 任何地图层都能显示（打印 region 前缀），不拒收
        adapter = CliAdapter()
        line = adapter.on_position(
            {"frame": "genshin-map", "region": "event_x", "x": 1, "y": 2, "confidence": 0.9}
        )
        self.assertIn("event_x", line)
        self.assertNotIn("not supported", line)

    def test_adapter_rejects_region_it_declares_unsupported(self):
        adapter = CliAdapter()
        adapter.regions = {"teyvat"}
        line = adapter.on_position(
            {"frame": "genshin-map", "region": "enkanomiya", "x": 1, "y": 2, "confidence": 0.9}
        )
        self.assertIn("not supported", line)

    def test_adapter_marks_stale(self):
        adapter = CliAdapter()
        line = adapter.on_position(
            {"frame": "genshin-map", "region": "teyvat", "x": 1, "y": 2, "stale": True, "age": 9}
        )
        self.assertIn("STALE", line)


if __name__ == "__main__":
    unittest.main()
