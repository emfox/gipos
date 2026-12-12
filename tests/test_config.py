import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from gipos.core.config import load_config
from gipos.core.errors import ConfigError


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.toml"

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("GIPOS_LOG_LEVEL", None)

    def write(self, text: str) -> None:
        self.path.write_text(textwrap.dedent(text), encoding="utf-8")

    def test_defaults_when_missing(self):
        cfg = load_config(self.path)
        self.assertEqual(cfg.http.bind, "127.0.0.1:8765")
        self.assertEqual(cfg.x11.roi, [59, 15, 218, 218])
        self.assertEqual(cfg.locate.confidence_min, 0.55)
        self.assertEqual(cfg.map.level_offset, 13)
        self.assertTrue(cfg.warnings)

    def test_unknown_key_reports_section_and_name(self):
        self.write(
            """
            [locate]
            confidence_mni = 0.5
            """
        )
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.path)
        message = str(ctx.exception)
        self.assertIn("locate", message)
        self.assertIn("confidence_mni", message)

    def test_out_of_range_reports_range(self):
        self.write(
            """
            [capture.x11]
            fps = 99
            """
        )
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.path)
        self.assertIn("fps", str(ctx.exception))
        self.assertIn("10", str(ctx.exception))

    def test_wrong_type(self):
        self.write(
            """
            [capture.x11]
            roi = "59,15,218,218"
            """
        )
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_top_level_key_is_rejected(self):
        self.write('frame = "genshin-map"\n')
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_env_override(self):
        os.environ["GIPOS_LOG_LEVEL"] = "debug"
        cfg = load_config(self.path)
        self.assertEqual(cfg.log.level, "debug")

    def test_bad_bind(self):
        self.write(
            """
            [bus.http]
            bind = "127.0.0.1"
            """
        )
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_valid_file(self):
        self.write(
            """
            [profile]
            active = "1080p"

            [bus.http]
            bind = "127.0.0.1:9000"

            [capture.x11]
            fps = 1.5
            roi = [10, 12, 200, 200]

            [locate]
            span_table_m = [360, 120, 180]
            """
        )
        cfg = load_config(self.path)
        self.assertEqual(cfg.profile.active, "1080p")
        self.assertEqual(cfg.http.bind, "127.0.0.1:9000")
        self.assertEqual(cfg.x11.fps, 1.5)
        self.assertEqual(cfg.locate.span_table_m, [360.0, 120.0, 180.0])


if __name__ == "__main__":
    unittest.main()
