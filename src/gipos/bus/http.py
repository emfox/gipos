"""HTTP 绑定：stdlib http.server，零额外依赖。

端点与状态码见 docs/interfaces.md §2.2；SSE（/stream）留到 M2，当前返回 501。
"""

from __future__ import annotations

import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from ..core.errors import BusError
from ..core.position import SCHEMA, InvalidPosition, Position
from .inproc import InprocBus, PublishResult


class _Handler(BaseHTTPRequestHandler):
    server_version = "gipos/0.1"
    protocol_version = "HTTP/1.1"

    # ---- 由 HttpBus 注入 ----
    bus: InprocBus
    max_body: int
    status_provider: Callable[[], dict[str, Any]] | None
    geo_provider: Callable[[str, str], dict[str, Any] | None] | None
    regions_provider: Callable[[], list[dict[str, Any]]] | None
    started_at: float
    sse_ping_s: int

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # 访问日志走事件日志，不刷 stderr

    # ---- 工具 ----

    def _send(self, status: int, payload: Any | None = None) -> None:
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _error(self, status: int, message: str, **detail: Any) -> None:
        payload = {"ok": False, "error": message, **detail}
        self._send(status, payload)

    def _read_json(self) -> Any:
        ctype = self.headers.get("Content-Type", "")
        if not ctype.lower().startswith("application/json"):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type must be application/json")
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "bad Content-Length")
            return None
        if length > self.max_body:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large", limit=self.max_body)
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._error(HTTPStatus.BAD_REQUEST, f"bad JSON: {exc}")
            return None

    # ---- 路由 ----

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.bus.closed:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "bus is closing")
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/position", "/pos"):
            self._send(HTTPStatus.OK, self.bus.latest().to_dict())
            return
        if path == "/health":
            self._send(HTTPStatus.OK, self._health())
            return
        if path == "/regions":
            if self.regions_provider is None:
                self._error(HTTPStatus.NOT_IMPLEMENTED, "regions not available")
                return
            self._send(HTTPStatus.OK, {"regions": self.regions_provider()})
            return
        if path == "/geo":
            query = parse_qs(parsed.query)
            frame = (query.get("frame") or ["genshin-map"])[0]
            region = (query.get("region") or ["teyvat"])[0]
            geo = self.geo_provider(frame, region) if self.geo_provider else None
            if geo is None:
                self._error(HTTPStatus.NOT_FOUND, "unknown frame/region", frame=frame, region=region)
                return
            self._send(HTTPStatus.OK, geo)
            return
        if path == "/stream":
            self._stream()
            return
        self._error(HTTPStatus.NOT_FOUND, f"no such path: {path}")

    def _chunk(self, text: str) -> None:
        payload = text.encode("utf-8")
        self.wfile.write(b"%X\r\n" % len(payload) + payload + b"\r\n")
        self.wfile.flush()

    def _stream(self) -> None:
        """SSE：单值语义 + 总线级 event_seq + 心跳；慢客户端丢弃旧事件而不是阻塞发布方。"""
        import queue

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        box: "queue.Queue[tuple[int, dict]]" = queue.Queue(maxsize=8)
        dropped = 0

        def on_position(pos, seq) -> None:
            nonlocal dropped
            try:
                box.put_nowait((seq, pos.to_dict()))
            except queue.Full:
                try:
                    box.get_nowait()
                    dropped += 1
                    box.put_nowait((seq, pos.to_dict()))
                except queue.Empty:
                    pass

        sub = self.bus.subscribe(on_position, with_seq=True)
        try:
            self._chunk("retry: 3000\n\n")
            while not self.bus.closed:
                try:
                    seq, payload = box.get(timeout=self.sse_ping_s)
                except queue.Empty:
                    self._chunk(": ping\n\n")
                    continue
                self._chunk(
                    f"event: position\nid: {seq}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                )
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            sub.close()
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass

    def do_POST(self) -> None:  # noqa: N802
        if self.bus.closed:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "bus is closing")
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path not in ("/position", "/pos"):
            self._error(HTTPStatus.NOT_FOUND, f"no such path: {path}")
            return
        body = self._read_json()
        if body is None:
            return
        try:
            position = Position.from_dict(body)
        except InvalidPosition as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        result: PublishResult = self.bus.publish(position)
        if not result.accepted:
            if result.reason == "source_locked":
                self._error(
                    HTTPStatus.CONFLICT,
                    "source is not the active source",
                    source=position.source,
                    active=self.bus.source_lock,
                )
            else:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, result.reason or "rejected")
            return
        self._send(HTTPStatus.ACCEPTED, {"ok": True, "seq": position.seq})

    # ---- 健康 ----

    def _health(self) -> dict[str, Any]:
        snap = self.bus.latest()
        payload: dict[str, Any] = {
            "ok": True,
            "uptime": round(time.monotonic() - self.started_at, 3),
            "schema": SCHEMA,
            "active_source": self.bus.source_lock or None,
            "subscribers": self.bus.subscriber_count,
            "publish_count": self.bus.publish_count,
            "reject_count": self.bus.reject_count,
            "last_publish_age": None if snap.age is None else round(snap.age, 3),
            "last_publish_seq": None if snap.position is None else snap.position.seq,
            "age_source": snap.age_source,
        }
        if self.status_provider is not None:
            try:
                payload.update(self.status_provider())
            except Exception as exc:  # 状态提供方失败不影响健康端点
                payload["status_error"] = str(exc)
        return payload


class HttpBus:
    def __init__(
        self,
        bus: InprocBus,
        bind: str = "127.0.0.1:8765",
        max_body_bytes: int = 4096,
        sse_ping_s: int = 15,
        max_subscribers: int = 16,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        geo_provider: Callable[[str, str], dict[str, Any] | None] | None = None,
        regions_provider: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.bus = bus
        host, _, port = bind.partition(":")
        self._bind = (host or "127.0.0.1", int(port))
        self._max_body = max_body_bytes
        self._sse_ping_s = max(1, int(sse_ping_s))
        handler = type(
            "GiposHandler",
            (_Handler,),
            {
                "bus": bus,
                "max_body": max_body_bytes,
                "sse_ping_s": self._sse_ping_s,
                "status_provider": staticmethod(status_provider) if status_provider else None,
                "geo_provider": staticmethod(geo_provider) if geo_provider else None,
                "regions_provider": staticmethod(regions_provider) if regions_provider else None,
                "started_at": time.monotonic(),
            },
        )
        self._handler = handler
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> str:
        host, port = self._bind
        actual = self._server.server_address[1] if self._server is not None else port
        return f"{host}:{actual}"

    @property
    def port(self) -> int:
        return self._server.server_address[1] if self._server is not None else self._bind[1]

    def start(self) -> None:
        if self._server is not None:
            return
        try:
            server = ThreadingHTTPServer(self._bind, self._handler)
        except OSError as exc:
            raise BusError(f"cannot bind {self.address}: {exc}") from exc
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="bus-http", daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self.start()
        assert self._thread is not None
        self._thread.join()

    def stop(self) -> None:
        if self._server is None:
            return
        self.bus.close()
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._server = None
