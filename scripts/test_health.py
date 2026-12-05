"""Tests for bounded, layered health observations with local fake dependencies."""
from __future__ import annotations

import http.client
import io
import json
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import health
from permissions import build_permissions_app
import controller as ctrl
import permissions


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"{}"):
        self.status = status
        self.body = io.BytesIO(body)

    def read(self, limit: int = -1):
        return self.body.read(limit)


class FakeConnection:
    responses: list = []
    requests: list = []
    deadlines: list = []

    def __init__(self, host: str, port: int, timeout: float):
        self.address = (host, port)
        self.deadlines.append(timeout)

    def request(self, method: str, path: str, headers: dict | None = None):
        self.requests.append((self.address, method, path))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        self.response = response

    def getresponse(self):
        return self.response

    def close(self):
        pass


class ProbeTests(unittest.TestCase):
    def setUp(self):
        FakeConnection.responses, FakeConnection.requests, FakeConnection.deadlines = [], [], []
        self.prober = health.HealthProber(clock=lambda: 1000.0, timeout=0.25,
                                          connection=FakeConnection)

    def test_dead_process_never_attempts_local_network(self):
        result = self.prober.probe(SimpleNamespace(alive=lambda: False), cache_seconds=0)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["components"]["process"]["alive"])
        self.assertEqual(result["components"]["port"]["state"], "unknown")
        self.assertEqual(result["components"]["api"]["state"], "unknown")
        self.assertEqual(result["components"]["authorization"]["state"], "unknown")
        self.assertEqual(result["inference"]["state"], "not_checked")
        self.assertEqual(FakeConnection.requests, [])

    def test_layers_do_not_mask_each_other(self):
        cases = (
            ([TimeoutError()], "degraded", "unknown", "unknown", "unknown", "not_checked"),
            ([FakeResponse(200, b'{"data":[]}')], "degraded", "reachable", "ok", "unavailable", "not_checked"),
            ([FakeResponse(401)], "degraded", "reachable", "ok", "unavailable", "not_checked"),
            ([FakeResponse(200, b'{"data":[{"id":"fixture"}]}')],
             "ready", "reachable", "ok", "ok", "not_checked"),
            ([FakeResponse(503)], "degraded", "reachable", "ok", "unknown", "not_checked"),
        )
        for responses, overall, port, api, auth, inference in cases:
            with self.subTest(auth=auth):
                FakeConnection.responses = list(responses)
                gateway = SimpleNamespace(alive=lambda: True)
                result = self.prober.probe(gateway, token=lambda: "fixture", cache_seconds=0)
                self.assertEqual(result["status"], overall)
                self.assertEqual(result["components"]["port"]["state"], port)
                self.assertEqual(result["components"]["api"]["state"], api)
                self.assertEqual(result["components"]["authorization"]["state"], auth)
                self.assertEqual(result["inference"]["state"], inference)

    def test_cache_is_time_bounded_and_bounded_duration(self):
        FakeConnection.responses = [FakeResponse(200, b'{"data":[]}')] * 3
        now = [1000.0]
        prober = health.HealthProber(clock=lambda: now[0], timeout=0.25,
                                     connection=FakeConnection)
        gateway = SimpleNamespace(alive=lambda: True)
        first = prober.probe(gateway, token=lambda: "fixture", cache_seconds=5)
        self.assertEqual(first, prober.probe(gateway))
        self.assertEqual(len(FakeConnection.requests), 1)
        now[0] += 6
        self.assertNotEqual(first, prober.probe(gateway, token=lambda: "fixture"))
        self.assertEqual(len(FakeConnection.requests), 2)
        self.assertTrue(all(value <= 0.25 for value in FakeConnection.deadlines))
        self.assertLessEqual(first["duration_ms"], 1000)

    def test_media_observation_is_coalesced_under_concurrency(self):
        FakeConnection.responses = [FakeResponse(200, b'{"data":[{"id":"fixture"}]}')]
        calls = []
        gateway = SimpleNamespace(alive=lambda: True)
        stub = patch.object(self.prober, "_token", lambda: "fixture")
        stub.start()
        self.addCleanup(stub.stop)

        def media():
            calls.append(1)
            return {"reachable": True, "healthy": 1, "total": 1}

        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(
                lambda _: self.prober.observation(gateway, media), range(32)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(FakeConnection.requests), 1)
        self.assertTrue(all(result["media"]["state"] == "ok" for result in results))

    def test_media_observation_does_not_mutate_cached_readiness(self):
        FakeConnection.responses = [FakeResponse(200, b'{"data":[{"id":"fixture"}]}')]
        gateway = SimpleNamespace(alive=lambda: True)
        media = lambda: {"reachable": True, "healthy": 1, "total": 1}
        readiness = self.prober.probe(gateway, token=lambda: "fixture")
        observed = self.prober.observation(gateway, media)
        self.assertIn("media", observed)
        self.assertNotIn("media", self.prober.probe(gateway, token=lambda: "fixture"))
        self.assertNotIn("media", readiness)

    def test_media_memory_error_degrades_to_unknown(self):
        gateway = SimpleNamespace(alive=lambda: False)

        def media():
            raise MemoryError("fixture exhaustion")

        result = self.prober.observation(gateway, media)
        self.assertEqual(result["media"], {"state": "unknown"})

    def test_explicit_inference_probe_is_opt_in_and_stream_complete(self):
        stream = io.BytesIO(
            b'data: {"model":"fixture","choices":[{"delta":{"content":"WBCC_OK"},'
            b'"finish_reason":null}]}\n\n'
            b'data: {"model":"fixture","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            b'data: [DONE]\n\n'
        )
        first, total = health.check_inference_stream(stream, "fixture", time.monotonic())
        self.assertLessEqual(first, total)
        for stream in (
            io.BytesIO(b'data: {"model":"fixture","choices":[{"delta":{"content":"WBCC_OK"},"finish_reason":"stop"}]}\n\n'),
            io.BytesIO(b'data: {"model":"fixture","choices":[{"delta":{"tool_calls":[{"index":0}]},"finish_reason":null}]}\n\ndata: [DONE]\n\n'),
        ):
            with self.assertRaises(ValueError):
                health.check_inference_stream(stream, "fixture", time.monotonic())


class HealthRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.log = root / "audit.log"
        self.controller = SimpleNamespace(
            gateway=SimpleNamespace(alive=lambda: True),
            media_status=lambda: {"reachable": True, "healthy": 1, "total": 1},
        )
        self.prober = health.HealthProber(clock=lambda: 1000.0, connection=FakeConnection)
        stub = patch.object(self.prober, "_token", lambda: "synthetic-token")
        stub.start()
        self.addCleanup(stub.stop)
        FakeConnection.responses = [FakeResponse(200, b'{"data":[{"id":"fixture"}]}')] * 4
        for name, value in (("ROOT", root), ("WEB_DATA", root)):
            stub = patch.object(ctrl, name, value)
            stub.start()
            self.addCleanup(stub.stop)
        stub = patch.object(permissions, "HealthProber", return_value=self.prober)
        stub.start()
        self.addCleanup(stub.stop)
        app = build_permissions_app(self.controller, root, bootstrap_password="Synthetic-fixture-password", bind_ip="127.0.0.1")
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def test_public_liveness_is_not_gateway_readiness(self):
        self.controller.gateway.alive = lambda: False
        for path, code in (("/livez", 200), ("/healthz", 200), ("/readyz", 503)):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, code)
        self.assertNotIn(b"token", self.client.get("/readyz").data)

    def test_synthetic_observations_do_not_touch_credentials(self):
        response = self.client.get("/readyz")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("inference=", response.get_data(as_text=True))

    def test_media_is_independent_of_gateway_readiness(self):
        self.controller.media_status = lambda: {
            "reachable": True, "healthy": 0, "total": 1,
        }
        FakeConnection.responses = [FakeResponse(200, b'{"data":[{"id":"fixture"}]}')]
        response = self.client.get("/readyz")
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["media"]["state"], "degraded")
        self.assertEqual(result["inference"]["state"], "not_checked")


if __name__ == "__main__":
    unittest.main()