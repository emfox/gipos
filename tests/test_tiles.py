import io
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from gipos.core.png import write_png
from gipos.maps.regions import Region
from gipos.maps.tiles import TileProvider, decode_image, sniff_format


def png_bytes(size: int = 256, color=(10, 200, 30)) -> bytes:
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = color
    image[0:8, 0:8] = (255, 255, 255)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
        path = Path(fh.name)
    try:
        write_png(path, image)
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


def webp_bytes(size: int = 256) -> bytes:
    from PIL import Image

    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = (40, 120, 200)  # 非红：避免与"红色占位瓦片"检测冲突
    buf = io.BytesIO()
    Image.fromarray(image).save(buf, format="WEBP")
    return buf.getvalue()


class _Handler(BaseHTTPRequestHandler):
    routes: dict[str, tuple[bytes, str]] = {}

    def log_message(self, *args):  # noqa: A003
        return

    def do_GET(self):  # noqa: N802
        item = self.routes.get(self.path)
        if item is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body, ctype = item
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server:
    def __init__(self, routes):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (_Handler,), {"routes": routes}))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"


def region(**over):
    base = dict(
        id="teyvat",
        site_key="提瓦特-base0",
        code="twt702",
        extend=None,
        center=(3568.0, 6969.0),
        size=(30370.0, 26624.0),
        tiles_offset=(-17408.0, -10240.0),
    )
    base.update(over)
    return Region(**base)


class SniffTest(unittest.TestCase):
    def test_png(self):
        self.assertEqual(sniff_format(png_bytes(8)), "png")

    def test_webp(self):
        self.assertEqual(sniff_format(webp_bytes(8)), "webp")

    def test_unknown(self):
        self.assertEqual(sniff_format(b"not an image"), "unknown")

    def test_decode_webp(self):
        image = decode_image(webp_bytes(16))
        self.assertEqual(image.shape, (16, 16, 3))


class TileProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.tiles = png_bytes(256)
        self.webp = webp_bytes(256)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, base: str, template: str | None = None) -> TileProvider:
        return TileProvider(
            regions={"teyvat": region()},
            tile_url_template=template or (base + "/tiles_{code}/{level}/{x}_{y}.{ext}"),
            level_offset=13,
            cache_dir=self.cache,
            epoch="test",
            timeout=2.0,
        )

    def test_url_uses_level_offset_and_code(self):
        provider = self.make("http://example.invalid")
        url = provider.url_for("teyvat", -3, 5, 7)
        self.assertEqual(url, "http://example.invalid/tiles_twt702/10/5_7.png")
        provider.close()

    def test_cache_path_is_region_scoped(self):
        provider = self.make("http://example.invalid")
        path = provider.cache_path("chasm_underground", -1, 3, 4)
        self.assertIn("chasm_underground", str(path))
        self.assertTrue(str(path).endswith("z-1/3_4"))
        provider.close()

    def test_prefetch_then_cache_hit(self):
        routes = {"/tiles_twt702/12/1_2.png": (self.tiles, "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            self.assertIsNone(provider.tile_nowait("teyvat", -1, 1, 2))
            provider.prefetch("teyvat", -1, [(1, 2)])
            deadline = time.time() + 5
            image = None
            while time.time() < deadline:
                image = provider.tile_nowait("teyvat", -1, 1, 2)
                if image is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(image, "tile never arrived")
            self.assertEqual(image.shape, (256, 256, 3))
            self.assertTrue(provider.cache_path("teyvat", -1, 1, 2).exists())
            self.assertEqual(provider.stats.formats.get("png"), 1)
            provider.close()

            # 换一个 provider：缓存命中，不再发请求（把服务器关掉也能读）
            provider2 = self.make(server.base)
            cached = provider2.tile_nowait("teyvat", -1, 1, 2)
            self.assertIsNotNone(cached)
            self.assertEqual(provider2.stats.fetched, 0)
            provider2.close()

    def test_webp_with_png_extension_is_sniffed(self):
        routes = {"/tiles_twt702/13/2_3.png": (self.webp, "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            image = provider.tile_blocking("teyvat", 0, 2, 3)
            self.assertEqual(image.shape[:2], (256, 256))
            self.assertEqual(provider.stats.formats.get("webp"), 1)
            provider.close()

    def test_404_is_not_fatal(self):
        with Server({}) as server:
            provider = self.make(server.base)
            provider.prefetch("teyvat", -3, [(9, 9)])
            deadline = time.time() + 3
            while time.time() < deadline and provider.stats.failed == 0:
                time.sleep(0.02)
            self.assertEqual(provider.stats.failed, 1)
            self.assertFalse(provider.cache_path("teyvat", -3, 9, 9).exists())
            provider.close()

    def test_unknown_region(self):
        from gipos.core.errors import MapError

        provider = self.make("http://example.invalid")
        with self.assertRaises(MapError):
            provider.tile_nowait("nope", -1, 0, 0)
        provider.close()

    def test_cache_limit_evicts_oldest(self):
        routes = {f"/tiles_twt702/13/{x}_0.png": (png_bytes(256), "image/png") for x in range(1, 6)}
        with Server(routes) as server:
            provider = self.make(server.base)
            provider.cache_limit_mb = 0.0001  # ≈100 B：每块瓦片都会超限
            for x in range(1, 6):
                provider.tile_blocking("teyvat", 0, x, 0)
                provider._enforce_limit()
            stats = provider.cache_stats()
            self.assertGreater(provider.evicted, 0)
            self.assertLessEqual(stats["bytes"], 200, f"cache 未收敛: {stats}")
            provider.close()

    def test_readonly_does_not_write(self):
        routes = {"/tiles_twt702/13/0_0.png": (png_bytes(256), "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            provider.cache_readonly = True
            image = provider.tile_blocking("teyvat", 0, 0, 0)
            self.assertEqual(image.shape, (256, 256, 3))
            self.assertFalse(provider.cache_path("teyvat", 0, 0, 0).exists())
            self.assertEqual(provider.cache_stats()["files"], 0.0)
            provider.close()

    def test_corrupt_cache_is_refetched(self):
        routes = {"/tiles_twt702/13/2_2.png": (png_bytes(256), "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            path = provider.cache_path("teyvat", 0, 2, 2)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"not an image at all")
            # 第一次：解码失败 → 删除 + 后台重下 → 返回 None 或稍后成功
            provider.tile_nowait("teyvat", 0, 2, 2)
            deadline = time.time() + 5
            image = None
            while time.time() < deadline:
                image = provider.tile_nowait("teyvat", 0, 2, 2)
                if image is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(image, "坏缓存没有被重下")
            self.assertFalse(path.read_bytes().startswith(b"not an image"))
            provider.close()

    def test_cache_stats(self):
        routes = {"/tiles_twt702/13/1_1.png": (png_bytes(256), "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            provider.tile_blocking("teyvat", 0, 1, 1)
            stats = provider.cache_stats()
            self.assertEqual(stats["files"], 1.0)
            self.assertGreater(stats["bytes"], 0.0)
            provider.close()

    def test_tile_too_large_is_rejected(self):
        from gipos.core.errors import MapError

        big = png_bytes(512)
        routes = {"/tiles_twt702/13/0_0.png": (big, "image/png")}
        with Server(routes) as server:
            provider = self.make(server.base)
            with self.assertRaises(MapError):
                provider.tile_blocking("teyvat", 0, 0, 0)
            provider.close()


if __name__ == "__main__":
    unittest.main()
