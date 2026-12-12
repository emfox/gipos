"""X11 采集的端到端冒烟：Xvfb + xclock（无真实游戏也能验证"抓到稳定 ROI"）。

没有 Xvfb/xclock 时整组跳过（CI 里装上即可）。
"""

import os
import shutil
import socket
import subprocess
import time
import unittest
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.errors import CaptureError
from gipos.profile.store import Profile, Roi

XVFB = shutil.which("Xvfb")
XCLOCK = shutil.which("xclock")


def _wait_for_display(display: str, timeout: float = 5.0) -> bool:
    path = Path("/tmp/.X11-unix") / f"X{display.lstrip(':')}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(XVFB and XCLOCK, "needs Xvfb and xclock")
def wait_for_content(provider, timeout: float = 5.0) -> np.ndarray:
    """xclock 在没有 WM 的 Xvfb 里可能要一会儿才画出来。"""
    deadline = time.time() + timeout
    image = provider.grab_full()
    while time.time() < deadline:
        if float(image.std()) > 1.0:
            return image
        time.sleep(0.1)
        image = provider.grab_full()
    return image


class X11CaptureTest(unittest.TestCase):
    display = ":97"

    @classmethod
    def setUpClass(cls):
        # Xvfb 以普通用户启动时无法创建 /tmp/.X11-unix（需要 root），先自己建好
        sock_dir = Path("/tmp/.X11-unix")
        try:
            sock_dir.mkdir(exist_ok=True)
            sock_dir.chmod(0o1777)
        except OSError:
            pass
        cls.xvfb = subprocess.Popen(
            [XVFB, cls.display, "-screen", "0", "800x600x24", "-extension", "GLX", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not _wait_for_display(cls.display):
            cls.xvfb.terminate()
            raise unittest.SkipTest("Xvfb did not start")
        cls.old_display = os.environ.get("DISPLAY")
        os.environ["DISPLAY"] = cls.display
        cls.clock = subprocess.Popen(
            [XCLOCK, "-geometry", "400x400"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # 等窗口真正 map 出来（机器繁忙时 0.5 s 不够）
        deadline = time.time() + 10.0
        while time.time() < deadline:
            probe = X11Provider(window_hint_regex="(?i)xclock", window_title_regex="xclock")
            try:
                probe.find_window()
                probe.close()
                break
            except Exception:
                probe.close()
                time.sleep(0.2)
        else:
            raise unittest.SkipTest("xclock window did not appear")

    @classmethod
    def tearDownClass(cls):
        for proc in (getattr(cls, "clock", None), getattr(cls, "xvfb", None)):
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if cls.old_display is not None:
            os.environ["DISPLAY"] = cls.old_display
        else:
            os.environ.pop("DISPLAY", None)

    def provider(self, **over):
        base = dict(window_hint_regex="(?i)xclock", window_title_regex="xclock")
        base.update(over)
        return X11Provider(**base)

    def test_finds_window_by_class(self):
        provider = self.provider()
        win = provider.find_window()
        try:
            self.assertIn("xclock", win.cls.lower())
            self.assertEqual((win.width, win.height), (400, 400))
        finally:
            provider.close()

    def test_grab_full_window(self):
        provider = self.provider()
        provider.find_window()
        image = wait_for_content(provider)
        provider.close()
        self.assertEqual(image.shape, (400, 400, 3))
        self.assertEqual(image.dtype, np.uint8)
        self.assertGreater(float(image.std()), 1.0)

    def test_roi_frames_are_stable(self):
        provider = self.provider(fps=10.0)
        profile = Profile(
            id="xvfb-200",
            roi=Roi(20, 20, 200, 200),
            client_size=(400, 400),
            rotation_mode="fixed",
            diameter_px=200,
        )
        provider.find_window()
        wait_for_content(provider)
        provider.open(profile)
        frames = []
        try:
            iterator = provider.frames()
            for _ in range(20):
                frames.append(next(iterator))
        finally:
            provider.close()
        sizes = {f.size for f in frames}
        self.assertEqual(sizes, {(200, 200)})
        self.assertEqual([f.meta["index"] for f in frames], list(range(1, 21)))
        self.assertEqual(frames[0].meta["client_size"], (400, 400))
        self.assertIn("capture_ms", frames[0].meta)
        self.assertLess(frames[0].meta["capture_ms"], 50.0)

    def test_roi_out_of_bounds_is_an_error(self):
        provider = self.provider()
        profile = Profile(
            id="oob",
            roi=Roi(300, 300, 200, 200),
            client_size=(400, 400),
            rotation_mode="fixed",
            diameter_px=200,
        )
        provider.open(profile)
        try:
            with self.assertRaises(CaptureError):
                next(provider.frames())
        finally:
            provider.close()

    def test_no_matching_window(self):
        provider = self.provider(window_hint_regex="(?i)no-such-window-xyz", window_title_regex="(?i)no-such-title-xyz")
        with self.assertRaises(CaptureError):
            provider.find_window()
        provider.close()

    def test_describe(self):
        provider = self.provider()
        provider.find_window()
        try:
            info = provider.describe()
            self.assertEqual(info["provider"], "x11")
            self.assertIn("xclock", (info["window"] or "").lower())
        finally:
            provider.close()


if __name__ == "__main__":
    unittest.main()
