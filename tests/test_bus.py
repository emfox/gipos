import json
import time
import unittest
import urllib.error
import urllib.request

from gipos.bus.http import HttpBus
from gipos.bus.inproc import InprocBus
from gipos.core.position import Position


def pos(**over):
    base = dict(
        frame="genshin-map",
        region="teyvat",
        x=1.0,
        y=2.0,
        confidence=0.9,
        ts=time.time(),
        stale=False,
        source="genshin-x11",
        origin="aaaaaaaa",
        seq=1,
    )
    base.update(over)
    return Position(**base)


class HttpBusTest(unittest.TestCase):
    def setUp(self):
        self.bus = InprocBus(source_lock="genshin-x11")
        self.http = HttpBus(
            self.bus,
            bind="127.0.0.1:0",
            geo_provider=self._geo,
            regions_provider=lambda: [{"id": "teyvat", "enabled": True}],
            status_provider=lambda: {"source_state": "publishing"},
        )
        self.http.start()
        self.base = f"http://127.0.0.1:{self.http.port}"

    def tearDown(self):
        self.http.stop()

    def _geo(self, frame, region):
        if frame != "genshin-map" or region != "teyvat":
            return None
        return {"frame": frame, "region": region, "k0_m_per_px": 0.7489, "center": [3568, 6969]}

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=2.0) as resp:
            return resp.status, json.loads(resp.read().decode())

    def post(self, path, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        req = urllib.request.Request(
            self.base + path, data=body, headers={"Content-Type": ctype}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "{}")

    # ---- 读取 ----

    def test_empty_position(self):
        status, body = self.get("/position")
        self.assertEqual(status, 200)
        self.assertTrue(body["empty"])
        self.assertIsNone(body["x"])

    def test_health(self):
        _, body = self.get("/health")
        self.assertTrue(body["ok"])
        self.assertEqual(body["schema"], "gipos/position/1")
        self.assertEqual(body["source_state"], "publishing")

    def test_geo_known_and_unknown(self):
        _, body = self.get("/geo?frame=genshin-map&region=teyvat")
        self.assertEqual(body["k0_m_per_px"], 0.7489)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/geo?frame=genshin-map&region=nope")
        self.assertEqual(ctx.exception.code, 404)

    def test_regions(self):
        _, body = self.get("/regions")
        self.assertEqual(body["regions"][0]["id"], "teyvat")

    def test_stream_is_sse(self):
        resp = urllib.request.urlopen(self.base + "/stream", timeout=2.0)
        try:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
        finally:
            resp.close()

    def test_unknown_path(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/nope")
        self.assertEqual(ctx.exception.code, 404)

    # ---- 发布 ----

    def test_publish_and_read_back(self):
        status, body = self.post("/position", pos().to_dict())
        self.assertEqual(status, 202)
        self.assertTrue(body["ok"])
        _, snap = self.get("/position")
        self.assertFalse(snap["empty"])
        self.assertEqual(snap["x"], 1.0)
        self.assertEqual(snap["seq"], 1)
        self.assertEqual(snap["age_source"], "mono")
        self.assertLess(snap["age"], 5)

    def test_pos_alias(self):
        self.assertEqual(self.post("/pos", pos(seq=2).to_dict())[0], 202)
        self.assertEqual(self.get("/pos")[1]["seq"], 2)

    def test_source_lock_conflict(self):
        status, body = self.post("/position", pos(source="replay", seq=3).to_dict())
        self.assertEqual(status, 409)
        self.assertEqual(body["active"], "genshin-x11")

    def test_bad_json(self):
        status, _ = self.post("/position", b"{not json")
        self.assertEqual(status, 400)

    def test_wrong_content_type(self):
        status, _ = self.post("/position", {"x": 1}, ctype="text/plain")
        self.assertEqual(status, 415)

    def test_invalid_position(self):
        payload = pos(seq=5).to_dict()
        payload.pop("origin")
        status, body = self.post("/position", payload)
        self.assertEqual(status, 400)
        self.assertIn("origin", body["error"])

    def test_body_too_large(self):
        wide = pos(seq=9).to_dict()
        wide["padding"] = "x" * 5000
        status, _ = self.post("/position", wide)
        self.assertEqual(status, 413)

    def test_options_is_cors_preflight(self):
        req = urllib.request.Request(
            self.base + "/position", method="OPTIONS",
            headers={"Origin": "https://example.invalid", "Access-Control-Request-Method": "POST"},
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")


class SubscriberTest(unittest.TestCase):
    def test_subscriber_receives_positions(self):
        bus = InprocBus(source_lock="genshin-x11")
        seen = []
        sub = bus.subscribe(seen.append)
        bus.publish(pos(seq=1))
        bus.publish(pos(seq=2))
        deadline = time.time() + 2.0
        while len(seen) < 1 and time.time() < deadline:
            time.sleep(0.01)
        sub.close()
        bus.close()
        self.assertTrue(seen)
        self.assertEqual(seen[-1].seq, 2)

    def test_stale_is_not_dropped_when_box_is_full(self):
        bus = InprocBus(source_lock="genshin-x11")
        seen = []
        sub = bus.subscribe(lambda p: (time.sleep(0.05), seen.append(p)))  # 慢订阅者
        for i in range(1, 6):
            bus.publish(pos(seq=i))
        bus.publish(pos(seq=6, stale=True))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if any(p.stale for p in seen):
                break
            time.sleep(0.01)
        sub.close()
        bus.close()
        self.assertTrue(any(p.stale for p in seen), f"stale was dropped: {[p.seq for p in seen]}")

    def test_closed_bus_rejects_publish(self):
        bus = InprocBus()
        bus.close()
        self.assertFalse(bus.publish(pos(seq=1)).accepted)

    def test_subscribe_limit(self):
        bus = InprocBus(max_subscribers=1)
        bus.subscribe(lambda p: None)
        with self.assertRaises(RuntimeError):
            bus.subscribe(lambda p: None)
        bus.close()


if __name__ == "__main__":
    unittest.main()
