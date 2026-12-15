"""kongying-web 适配器的静态资源与本地服务（不测浏览器行为）。"""

import functools
import unittest
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent.parent / "adapters" / "kongying-web"


class AdapterFilesTest(unittest.TestCase):
    def test_userscript_has_metadata_and_contract(self):
        text = (ADAPTER_DIR / "gipos.user.js").read_text(encoding="utf-8")
        self.assertIn("==UserScript==", text)
        self.assertIn("@run-at", text)
        self.assertIn("document-start", text)
        self.assertIn("/position", text)
        self.assertIn("/geo", text)
        # 不得修改站点、不得用内联注入
        self.assertNotIn("document.write", text)

    def test_testpage_references_adapter(self):
        html = (ADAPTER_DIR / "testpage.html").read_text(encoding="utf-8")
        self.assertIn("gipos.user.js", html)
        self.assertIn("fake-leaflet.js", html)

    def test_fake_leaflet_exposes_linear_crs(self):
        js = (ADAPTER_DIR / "fake-leaflet.js").read_text(encoding="utf-8")
        self.assertIn("window.L", js)
        self.assertIn("project", js)


class ServeTest(unittest.TestCase):
    def test_static_server_serves_testpage(self):
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(ADAPTER_DIR))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        import threading

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/testpage.html", timeout=5) as resp:
                body = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("kongying-web", body)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
