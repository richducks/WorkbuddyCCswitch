#!/usr/bin/env python3
"""S1-05 media long-task isolation regressions. Loopback only, no real wb2api.

Covers the unified /mcp passthrough: chunked forwarding, client-disconnect
cancellation before the upstream answers and mid-body, the in-flight cap,
the unchanged legacy header ceiling, and console status-query latency while
long media calls are in flight under the real waitress configuration.
"""
import http.client
import http.cookiejar
import http.server
import importlib
import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

boot = importlib.import_module("boot")
ctrl = importlib.import_module("controller")

REAL_HTTPCONNECTION = http.client.HTTPConnection
SYNTHETIC_KEY = "synthetic-media-key-not-a-real-secret"
ADMIN_PASSWORD = "Synthetic-Admin-481!"
ROTATED_PASSWORD = "Synthetic-Rotated-693!"
JSON_OK = b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'


# ---------- scripted stand-in for wb2api ----------

def send_json(handler, status, body, content_type="application/json", headers=()):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    for name, value in headers:
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
    handler.wfile.flush()


def json_plan(body=JSON_OK, status=200, headers=()):
    return lambda handler: send_json(handler, status, body, headers=headers)


def sse_plan(chunks, gap):
    """text/event-stream with chunked framing, one SSE event every `gap` seconds."""
    def plan(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        try:
            for chunk in chunks:
                time.sleep(gap)
                handler.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                handler.wfile.flush()
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            handler.record_cancelled()
    return plan


def hold_plan(gate, answer=JSON_OK):
    """Block the response until `gate` is set; record cancellation when the client vanishes first."""
    def plan(handler):
        handler.connection.settimeout(0.05)
        try:
            while not gate.wait(0.1):
                try:
                    data = handler.connection.recv(1, socket.MSG_PEEK)
                except socket.timeout:
                    continue
                if data == b"":
                    handler.record_cancelled()
                    return
        finally:
            handler.connection.settimeout(None)
        send_json(handler, 200, answer)
    return plan


def reset_plan(handler):
    """Upstream drops the connection without answering."""
    handler.connection.shutdown(socket.SHUT_RDWR)


class FakeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.serve()

    def do_HEAD(self):
        self.serve()

    def do_POST(self):
        self.serve()

    def do_DELETE(self):
        self.serve()

    def serve(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        server = self.server
        with server.lock:
            server.requests.append((self.command, self.path, {k: v for k, v in self.headers.items()}))
            plan = server.plan
        server.arrived.set()
        plan(self)

    def record_cancelled(self):
        with self.server.lock:
            self.server.cancelled.append(self.path)


class FakeUpstream(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeHandler)
        self.lock = threading.Lock()
        self.requests = []
        self.cancelled = []
        self.plan = json_plan()
        self.arrived = threading.Event()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def count(self):
        with self.lock:
            return len(self.requests)

    def cancelled_count(self):
        with self.lock:
            return len(self.cancelled)

    def wait_for(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()


def redirect_controller_upstream(port):
    """Point the controller's upstream at the fake wb2api without touching urllib."""
    fake_http = SimpleNamespace(client=SimpleNamespace(
        HTTPException=http.client.HTTPException,
        HTTPConnection=lambda host, upstream_port, timeout=None:
        REAL_HTTPCONNECTION("127.0.0.1", port, timeout=timeout)))
    return patch.object(ctrl, "http", fake_http)


def p95(samples):
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


# ---------- controller-level behaviour ----------

class MediaMcpTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        for name in ("ROOT", "WEB_DATA"):
            stub = patch.object(ctrl, name, Path(work.name))
            stub.start()
            self.addCleanup(stub.stop)
        self.console = ctrl.Controller(SimpleNamespace(version="test", alive=lambda: True))
        self.upstream = FakeUpstream()
        self.addCleanup(self.upstream.shutdown)
        self.addCleanup(self.upstream.server_close)
        for stub in (redirect_controller_upstream(self.upstream.server_port),
                     patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "1"}),
                     patch.object(ctrl, "MEDIA_MCP_POLL_SECONDS", 0.05)):
            stub.start()
            self.addCleanup(stub.stop)
        self.reset_gate()
        self.addCleanup(self.reset_gate)
        self.gate = threading.Event()

    @staticmethod
    def reset_gate():
        ctrl._MCP_GATE = None

    def call(self, disconnected=None, **overrides):
        kwargs = dict(method="POST", body=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
                      content_type="application/json",
                      forward_headers={"Authorization": "Bearer " + SYNTHETIC_KEY},
                      disconnected=disconnected)
        kwargs.update(overrides)
        return self.console.media_mcp(**kwargs)

    def assert_followup_succeeds(self, message):
        self.upstream.plan = json_plan()
        status, body, _ = self.call()
        self.assertEqual(status, 200, message)
        self.assertEqual(b"".join(body), JSON_OK)

    def test_json_response_is_forwarded_intact_with_protocol_headers(self):
        self.upstream.plan = json_plan(headers=(("Mcp-Session-Id", "synthetic-session"),
                                                ("X-Internal-Secret", "must-not-leak")))
        status, body, headers = self.call(forward_headers={
            "Authorization": "Bearer " + SYNTHETIC_KEY, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18", "Mcp-Session-Id": "synthetic-session"})
        self.assertEqual((status, b"".join(body)), (200, JSON_OK))
        self.assertEqual(headers, {"Content-Type": "application/json", "Mcp-Session-Id": "synthetic-session"})
        method, path, seen = self.upstream.requests[0]
        seen = {name.lower(): value for name, value in seen.items()}
        self.assertEqual((method, path), ("POST", "/mcp"))
        self.assertEqual(seen.get("authorization"), "Bearer " + SYNTHETIC_KEY)
        self.assertEqual(seen.get("content-type"), "application/json")
        self.assertEqual(seen.get("mcp-protocol-version"), "2025-06-18")
        self.assertEqual(seen.get("accept"), "application/json, text/event-stream")

    def test_upstream_status_passes_through_and_error_releases_the_slot(self):
        self.upstream.plan = json_plan(body=b'{"error":"denied"}', status=401)
        status, body, _ = self.call()
        self.assertEqual((status, b"".join(body)), (401, b'{"error":"denied"}'))
        self.upstream.plan = reset_plan
        with self.assertRaises(http.client.HTTPException):
            self.call()
        self.assert_followup_succeeds("the in-flight slot must be free after an upstream error")

    def test_closing_response_before_first_iteration_releases_its_resources(self):
        self.upstream.plan = json_plan()
        status, body, _ = self.call()
        self.assertEqual(status, 200)
        body.close()
        body.close()
        self.assert_followup_succeeds("closing an unused body must release the slot exactly once")

    def test_close_media_response_releases_gate_despite_double_close_failure(self):
        """response/conn 关闭都失败时，闸门仍恰好释放一次（清理语义在拆分后保持）。"""
        gate = Mock()
        response = Mock()
        response.close.side_effect = OSError("response close failed")
        conn = Mock()
        conn.close.side_effect = OSError("conn close failed")
        watch = Mock()
        with self.assertRaises(OSError):
            ctrl.close_media_response(conn, response, gate, watch)
        response.close.assert_called_once()
        conn.close.assert_called_once()
        gate.release.assert_called_once()
        watch.close.assert_called_once()

    def test_mcp_falls_back_to_server_key_when_forward_auth_is_empty(self):
        """空 Authorization 转发值被丢弃并回退到服务端密钥；其余头照常透传。"""
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        config = Path(work.name) / "synthetic-config.json"
        server_key = "synthetic-server-key-not-a-real-secret"
        config.write_text(json.dumps({"api_key": server_key}), encoding="utf-8")
        self.upstream.plan = json_plan()
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}):
            status, body, _ = self.call(forward_headers={"Authorization": "",
                                                         "Accept": "text/event-stream"})
        self.assertEqual(status, 200)
        list(body)
        method, path, seen = self.upstream.requests[0]
        seen = {name.lower(): value for name, value in seen.items()}
        self.assertEqual((method, path), ("POST", "/mcp"))
        self.assertEqual(seen.get("authorization"), "Bearer " + server_key)
        self.assertEqual(seen.get("accept"), "text/event-stream")

    def test_sse_body_is_forwarded_chunk_by_chunk_before_completion(self):
        chunks = [b"event: message\ndata: {\"n\":1}\n\n", b"event: message\ndata: {\"n\":2}\n\n",
                  b"event: message\ndata: {\"n\":3}\n\n"]
        self.upstream.plan = sse_plan(chunks, gap=0.3)
        started = time.monotonic()
        status, body, headers = self.call()
        arrivals = []
        received = []
        for chunk in body:
            arrivals.append(time.monotonic() - started)
            received.append(chunk)
        self.assertEqual((status, headers), (200, {"Content-Type": "text/event-stream"}))
        self.assertEqual(b"".join(received), b"".join(chunks))
        self.assertLess(arrivals[0], 0.6, "first event must arrive before the stream completes")
        self.assertGreaterEqual(arrivals[-1], 0.9)
        self.assert_followup_succeeds("the in-flight slot must be free once the body is consumed")

    def test_client_disconnect_before_upstream_answer_cancels_upstream(self):
        self.upstream.plan = hold_plan(self.gate)
        gone_at = time.monotonic() + 0.3
        started = time.monotonic()
        status, body, headers = self.call(disconnected=lambda: time.monotonic() >= gone_at)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual((status, body, headers), (499, b"", {}))
        self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == 1, timeout=3.0),
                        "upstream must observe the closed connection")
        self.gate.set()
        self.assert_followup_succeeds("the in-flight slot must be free after cancellation")

    def test_client_disconnect_while_upstream_headers_are_incomplete(self):
        partial_sent = threading.Event()

        def plan(handler):
            handler.connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
            partial_sent.set()
            hold_plan(self.gate)(handler)

        self.upstream.plan = plan
        gone_at = time.monotonic() + 0.2
        with patch.object(ctrl, "MEDIA_MCP_TIMEOUT", 0.8):
            result = self.call(disconnected=lambda: partial_sent.is_set() and time.monotonic() >= gone_at)
        self.assertEqual(result, (499, b"", {}))
        self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == 1, timeout=2.0))
        self.assert_followup_succeeds("disconnect during partial headers must release the slot")

    def test_client_disconnect_during_a_blocked_body_read(self):
        first = b"data: first\n\n"

        def plan(handler):
            handler.connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                                       b"Connection: close\r\n\r\n" + b"%x\r\n" % len(first) + first + b"\r\n")
            hold_plan(self.gate)(handler)

        self.upstream.plan = plan
        gone_at = float("inf")
        with patch.object(ctrl, "MEDIA_MCP_TIMEOUT", 0.8):
            status, body, _ = self.call(disconnected=lambda: time.monotonic() >= gone_at)
            self.addCleanup(body.close)
            self.assertEqual(status, 200)
            self.assertEqual(next(body), first)
            gone_at = time.monotonic() + 0.2
            with self.assertRaises(StopIteration):
                next(body)
        self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == 1, timeout=2.0))
        self.assert_followup_succeeds("disconnect during a blocked body read must release the slot")

    def test_client_disconnect_mid_body_stops_reading_upstream(self):
        self.upstream.plan = sse_plan([b"data: %d\n\n" % n for n in range(6)], gap=0.3)
        flag = SimpleNamespace(gone=False)
        status, body, _ = self.call(disconnected=lambda: flag.gone)
        iterator = iter(body)
        self.assertEqual(next(iterator), b"data: 0\n\n")
        flag.gone = True
        started = time.monotonic()
        with self.assertRaises(StopIteration):
            next(iterator)
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == 1, timeout=3.0))
        self.assert_followup_succeeds("the in-flight slot must be free after a mid-body disconnect")

    def test_inflight_cap_answers_429_without_touching_upstream(self):
        self.upstream.plan = hold_plan(self.gate)
        results = []
        worker = threading.Thread(target=lambda: results.append(self.call(disconnected=lambda: False)))
        worker.start()
        self.assertTrue(self.upstream.arrived.wait(5.0))
        started = time.monotonic()
        status, body, headers = self.call()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body), {"error": "媒体网关繁忙，请稍后重试", "retryable": True, "inflightLimit": 1})
        self.assertEqual(headers["Retry-After"], "5")
        self.assertEqual(self.upstream.count(), 1, "a capped call must never reach the upstream")
        self.gate.set()
        worker.join(5.0)
        self.assertEqual((results[0][0], b"".join(results[0][1])), (200, JSON_OK))
        self.assert_followup_succeeds("the slot is released when the long call finishes")

    def test_inflight_limit_defaults_and_validation(self):
        for raw, expected in ((None, 6), ("3", 3), ("6", 6), ("7", 6), ("16", 6),
                              ("0", 6), ("abc", 6), ("-2", 6)):
            with patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": raw} if raw is not None else {}, clear=False):
                if raw is None:
                    os.environ.pop("WB_MEDIA_MCP_MAX_INFLIGHT", None)
                self.assertEqual(ctrl.media_mcp_inflight_limit(), expected, raw)
                self.assertEqual(ctrl.media_mcp_gate()._initial_value, expected)

    def test_header_wait_keeps_the_legacy_ceiling_instead_of_extending_it(self):
        self.upstream.plan = hold_plan(self.gate)
        with patch.object(ctrl, "MEDIA_MCP_TIMEOUT", 0.3):
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                self.call(disconnected=lambda: False)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == 1, timeout=3.0))
        self.gate.set()
        self.assert_followup_succeeds("a timeout must release the slot")

    def test_waitress_server_configuration_keeps_lookahead_for_disconnect_probe(self):
        from unittest.mock import MagicMock
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        with patch("waitress.create_server", return_value=MagicMock()) as factory, \
                patch.object(boot, "WEB_DATA", Path(work.name)):
            boot.build_permissions_server(Mock())
        kwargs = factory.call_args.kwargs
        self.assertEqual((kwargs["threads"], kwargs["channel_timeout"]), (16, 960))
        self.assertEqual(kwargs["channel_request_lookahead"], 1)


# ---------- end-to-end under the real waitress configuration ----------

class MediaIsolationUnderWaitress(unittest.TestCase):
    def setUp(self):
        from permissions import build_permissions_app
        from waitress.server import create_server

        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name) / "state"
        self.state.mkdir()
        for name in ("ROOT", "WEB_DATA"):
            stub = patch.object(ctrl, name, Path(work.name))
            stub.start()
            self.addCleanup(stub.stop)
        self.console = ctrl.Controller(SimpleNamespace(version="test", alive=lambda: True))
        self.upstream = FakeUpstream()
        self.addCleanup(self.upstream.shutdown)
        self.addCleanup(self.upstream.server_close)
        for stub in (redirect_controller_upstream(self.upstream.server_port),
                     patch.object(ctrl, "MEDIA_MCP_POLL_SECONDS", 0.05)):
            stub.start()
            self.addCleanup(stub.stop)
        MediaMcpTests.reset_gate()
        self.addCleanup(MediaMcpTests.reset_gate)
        self.gate = threading.Event()

        controller = Mock()
        controller.gateway.alive.return_value = True
        controller.status.return_value = {"gatewayAlive": True, "accounts": [], "sessions": [],
                                          "hermes": {"hasKey": False, "providerEntry": {}}, "bridgeUrl": ""}
        controller.media_status.return_value = {"reachable": False, "healthy": 0, "total": 0}
        controller.media_mcp.side_effect = self.console.media_mcp
        self.app = build_permissions_app(controller, self.state, bootstrap_password=ADMIN_PASSWORD,
                                         bind_ip="127.0.0.1")
        self.server = create_server(self.app, host="127.0.0.1", port=0, threads=16, channel_timeout=960,
                                    channel_request_lookahead=1, max_request_body_size=1_000_000)
        self.base = f"http://127.0.0.1:{self.server.effective_port}"
        self.loop = threading.Thread(target=self.server.run, daemon=True)
        self.loop.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.close()
        self.server.task_dispatcher.shutdown()
        self.loop.join(5.0)

    def get(self, path, cookie=None):
        request = urllib.request.Request(self.base + path, headers={"Cookie": cookie} if cookie else {})
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read()

    def login_and_rotate_password(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

        def csrf(body):
            return re.search(rb'name="csrf_token"[^>]+value="([^"]+)"', body)[1].decode()

        def login(password):
            page = opener.open(self.base + "/login/", timeout=15).read()
            opener.open(self.base + "/login/", data=urllib.parse.urlencode({
                "username": "admin", "password": password, "csrf_token": csrf(page)}).encode(),
                timeout=15).read()

        login(ADMIN_PASSWORD)
        page = opener.open(self.base + "/initial-password", timeout=15).read()
        opener.open(self.base + "/initial-password", data=urllib.parse.urlencode({
            "current_password": ADMIN_PASSWORD, "new_password": ROTATED_PASSWORD,
            "csrf_token": csrf(page)}).encode(), timeout=15).read()
        login(ROTATED_PASSWORD)  # the rotation invalidates the earlier session
        cookie = "; ".join(f"{c.name}={c.value}" for c in jar)
        status, body = self.get("/api/summary", cookie)
        self.assertEqual((status, json.loads(body)["gatewayAlive"]), (200, True))
        return cookie

    def mcp_call(self, timeout=30):
        request = urllib.request.Request(self.base + "/mcp", data=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
                                         headers={"Authorization": "Bearer " + SYNTHETIC_KEY,
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_response_factory_failure_closes_the_untransferred_body(self):
        with patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "1"}):
            self.upstream.plan = json_plan()
            with self.app.test_request_context("/mcp", method="POST",
                                               headers={"Authorization": "Bearer " + SYNTHETIC_KEY}), \
                    patch("permissions.Response", side_effect=ValueError("synthetic response factory failure")):
                with self.assertRaisesRegex(ValueError, "synthetic response factory failure"):
                    self.app.view_functions["media_mcp"]()
            self.assertEqual(self.mcp_call(timeout=5), (200, JSON_OK))

    def test_response_factory_failure_survives_body_close_failure(self):
        close = ctrl.MediaResponseBody.close
        failure = ValueError("synthetic response factory failure")

        def close_with_response_failure(body):
            response_close = body.response.close

            def close_then_fail():
                response_close()
                raise OSError("synthetic upstream response close failure")

            with patch.object(body.response, "close", new=close_then_fail):
                close(body)

        with patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "1"}):
            self.upstream.plan = json_plan()
            with self.app.test_request_context("/mcp", method="POST",
                                               headers={"Authorization": "Bearer " + SYNTHETIC_KEY}), \
                    patch("permissions.Response", side_effect=failure), \
                    patch.object(ctrl.MediaResponseBody, "close", new=close_with_response_failure):
                with self.assertRaises(ValueError) as raised:
                    self.app.view_functions["media_mcp"]()
            self.assertIs(raised.exception, failure)
            self.assertEqual(self.mcp_call(timeout=5), (200, JSON_OK))

    def test_waitress_releases_slot_for_head_and_bodyless_statuses(self):
        with patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "1"}):
            for method, status in (("HEAD", 200), ("POST", 204), ("POST", 304)):
                with self.subTest(method=method, status=status):
                    self.upstream.plan = json_plan(body=b"", status=status)
                    conn = REAL_HTTPCONNECTION(urllib.parse.urlsplit(self.base).netloc, timeout=5)
                    try:
                        conn.request(method, "/mcp", headers={"Authorization": "Bearer " + SYNTHETIC_KEY})
                        with conn.getresponse() as response:
                            self.assertEqual((response.status, response.read()), (status, b""))
                    finally:
                        conn.close()
                    self.upstream.plan = json_plan()
                    self.assertEqual(self.mcp_call(timeout=5), (200, JSON_OK))

    @patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "16"})
    def test_status_queries_stay_fast_while_long_media_calls_hold_the_mcp_cap(self):
        cookie = self.login_and_rotate_password()
        self.upstream.plan = hold_plan(self.gate)
        workers, results = [], []
        for _ in range(ctrl.MEDIA_MCP_MAX_INFLIGHT_DEFAULT):
            worker = threading.Thread(target=lambda: results.append(self.mcp_call()))
            worker.start()
            workers.append(worker)
        self.assertTrue(self.upstream.wait_for(
            lambda: self.upstream.count() == ctrl.MEDIA_MCP_MAX_INFLIGHT_DEFAULT, timeout=10.0))
        started = time.monotonic()
        status, body = self.mcp_call()
        error = json.loads(body)
        self.assertEqual((status, error["retryable"], error["inflightLimit"]), (429, True, 6))
        self.assertLess(time.monotonic() - started, 2.0)

        latencies = []
        lock = threading.Lock()

        def hammer():
            for _ in range(5):
                t0 = time.monotonic()
                status, body = self.get("/api/summary", cookie)
                assert status == 200 and json.loads(body)["gatewayAlive"] is True, (status, body[:80])
                with lock:
                    latencies.append(time.monotonic() - t0)

        threads = [threading.Thread(target=hammer) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30.0)
        self.assertEqual(len(latencies), 50)
        self.assertFalse(self.gate.is_set(), "the long calls must still be in flight during the measurement")
        self.assertEqual(self.upstream.count(), ctrl.MEDIA_MCP_MAX_INFLIGHT_DEFAULT)
        p95_seconds = p95(latencies)
        print(f"Waitress MCP isolation: {len(latencies)} successful status requests, P95={p95_seconds:.3f}s")
        self.assertLessEqual(p95_seconds, 0.5)

        self.gate.set()
        for worker in workers:
            worker.join(15.0)
        self.assertEqual(results, [(200, JSON_OK)] * ctrl.MEDIA_MCP_MAX_INFLIGHT_DEFAULT)
        self.assertEqual(self.mcp_call(), (200, JSON_OK), "slots are released once the long calls finish")

    def test_raw_client_disconnect_releases_the_thread_and_cancels_upstream(self):
        partial_headers = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        first_event = b"data: first\n\n"
        partial_body = (partial_headers + b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                        + b"%x\r\n" % len(first_event) + first_event + b"\r\n")
        port = urllib.parse.urlsplit(self.base).port
        assert port is not None
        for prefix in (b"", partial_headers, partial_body):
            with self.subTest(prefix=prefix), patch.dict(os.environ, {"WB_MEDIA_MCP_MAX_INFLIGHT": "1"}):
                sent = threading.Event()
                cancelled = self.upstream.cancelled_count()

                def plan(handler):
                    handler.connection.sendall(prefix)
                    sent.set()
                    hold_plan(self.gate)(handler)

                self.upstream.plan = plan
                with socket.create_connection(("127.0.0.1", port), timeout=5.0) as client:
                    client.sendall(b"POST /mcp HTTP/1.1\r\nHost: console\r\nAuthorization: Bearer "
                                   + SYNTHETIC_KEY.encode()
                                   + b"\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
                    self.assertTrue(sent.wait(5.0))
                    if prefix == partial_body:
                        received = bytearray()
                        while first_event not in received:
                            chunk = client.recv(4096)
                            self.assertTrue(chunk, "stream closed before forwarding the first event")
                            received.extend(chunk)
                    else:
                        time.sleep(0.2)
                self.assertTrue(self.upstream.wait_for(lambda: self.upstream.cancelled_count() == cancelled + 1,
                                                       timeout=5.0),
                                "waitress must observe the FIN and the controller must close the upstream")
                self.upstream.plan = json_plan()
                self.assertEqual(self.mcp_call(timeout=5), (200, JSON_OK), "the slot must be free after disconnect")


if __name__ == "__main__":
    unittest.main()