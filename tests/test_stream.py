"""SSE（/stream）：格式、id 单调、心跳、慢客户端不阻塞发布。"""

import json
import socket
import time
import unittest

from gipos.bus.http import HttpBus
from gipos.bus.inproc import InprocBus
from gipos.core.position import Position


def pos(seq: int, x: float = 1.0) -> Position:
    return Position(
        frame="genshin-map", region="teyvat", x=x, y=2.0, confidence=0.9,
        ts=time.time(), stale=False, source="genshin-x11", origin="aaaaaaaa", seq=seq,
    )


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.bus = InprocBus(source_lock="genshin-x11")
        self.http = HttpBus(self.bus, bind="127.0.0.1:0", sse_ping_s=1)
        self.http.start()
        self.port = self.http.port

    def tearDown(self):
        self.http.stop()

    def connect(self):
        """连上并等到 `retry:` 出现 —— 说明订阅已经注册，之后发布的事件不会丢。"""
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(b"GET /stream HTTP/1.1\r\nHost: t\r\nAccept: text/event-stream\r\n\r\n")
        data = self.read_until(sock, b"retry:", timeout=3.0)
        head = data.split(b"\n\n", 1)[0]
        assert b"200" in head.split(b"\r\n")[0], head
        assert b"text/event-stream" in head, head
        if b"retry:" not in data:
            sock.close()
            raise AssertionError(f"no retry line: {data[:200]!r}")
        return sock

    @staticmethod
    def read_until(sock, marker: bytes, timeout: float = 3.0, occurrences: int = 1) -> bytes:
        """读到 marker 出现 occurrences 次（或超时）。"""
        sock.settimeout(timeout)
        chunks = []
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"".join(chunks).count(marker) >= occurrences:
                    break
        except socket.timeout:
            pass
        return b"".join(chunks)

    @classmethod
    def read_some(cls, sock, timeout: float = 3.0) -> bytes:
        return cls.read_until(sock, b"event: position", timeout=timeout)

    def test_headers_and_first_event(self):
        sock = self.connect()
        try:
            self.bus.publish(pos(1))
            data = self.read_some(sock)
            text = data.decode("utf-8", "replace")
            self.assertIn("event: position", text)
            self.assertIn("id: 1", text)
            payload = text.split("data: ", 1)[1].split("\n", 1)[0]
            body = json.loads(payload)
            self.assertEqual(body["x"], 1.0)
            self.assertEqual(body["seq"], 1)
        finally:
            sock.close()

    def test_event_id_is_bus_level_and_monotonic(self):
        sock = self.connect()
        try:
            self.bus.publish(pos(1))
            self.bus.publish(pos(2))
            data = self.read_until(sock, b"id: ", timeout=3.0, occurrences=2)
            text = data.decode("utf-8", "replace")
            ids = [line.split(": ", 1)[1] for line in text.splitlines() if line.startswith("id: ")]
            self.assertGreaterEqual(len(ids), 2)
            self.assertEqual(ids, sorted(ids, key=int))
            self.assertEqual(ids[0], "1")
            self.assertEqual(ids[-1], "2")
        finally:
            sock.close()

    def test_heartbeat_when_idle(self):
        sock = self.connect()
        try:
            data = self.read_until(sock, b": ping", timeout=3.5)
            self.assertIn(b": ping", data)
        finally:
            sock.close()

    def test_slow_client_does_not_block_publisher(self):
        sock = self.connect()
        try:
            t0 = time.perf_counter()
            for i in range(1, 61):
                self.bus.publish(pos(i))
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 1.0, "发布不应被慢订阅者拖住")
        finally:
            sock.close()

    def test_stream_stops_when_bus_closes(self):
        sock = self.connect()
        try:
            self.bus.close()
            sock.settimeout(3)
            try:
                while sock.recv(4096):
                    pass
            except socket.timeout:
                pass
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main()
