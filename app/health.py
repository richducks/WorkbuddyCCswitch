"""Bounded local health observations, with explicit opt-in inference checks."""
from __future__ import annotations

import copy
import http.client
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request

from flask import Flask, jsonify

from checkin import read_private
from probe import check_inference_stream as probe_inference_stream

CACHE_SECONDS = 5.0
PROBE_TIMEOUT = 1.0


def _models_request(port: int, token: str | None, timeout: float, connection=None):
    factory = connection or http.client.HTTPConnection
    conn = factory("127.0.0.1", port, timeout=timeout)
    try:
        headers = {"Authorization": "Bearer " + token} if token is not None else {}
        conn.request("GET", "/v1/models", headers=headers)
        return conn, conn.getresponse()
    except BaseException:
        conn.close()
        raise


class HealthProber:
    """Observe local process/port/API without causing upstream inference or check-ins."""

    def __init__(self, *, port: int | None = None, config: Path | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 timeout: float = PROBE_TIMEOUT, connection=None):
        self.port = int(port if port is not None else os.environ.get("GW_PORT", "8317"))
        self.config = config or Path(os.environ.get("GW_ROOT", "/data/gateway")) / "config.json"
        self.clock = clock
        self.timeout = min(max(timeout, 0.01), 5.0)
        self.connection = connection or http.client.HTTPConnection
        self._lock = threading.RLock()
        self._cached: tuple[float, dict] | None = None
        self._observed: tuple[float, dict] | None = None

    def _token(self) -> str:
        doc = json.loads(read_private(self.config))
        token = doc["gateway"]["apiKey"]
        if not isinstance(token, str) or not token:
            raise ValueError("gateway API key is unavailable")
        return token

    def probe(self, gateway, token: Callable[[], str] | None = None,
              cache_seconds: float = CACHE_SECONDS) -> dict:
        """Return local readiness without upstream inference or account actions."""
        with self._lock:
            now = self.clock()
            if cache_seconds > 0 and self._cached is not None and now - self._cached[0] < cache_seconds:
                return copy.deepcopy(self._cached[1])
            started = self.clock()
            alive = bool(gateway.alive())
            components = {
                "process": {"alive": alive},
                "port": {"state": "unknown"},
                "api": {"state": "unknown"},
                "authorization": {"state": "unknown"},
            }
            if alive:
                conn = None
                try:
                    conn, response = _models_request(
                        self.port, (token or self._token)(), self.timeout, self.connection)
                    body = response.read(1024 * 1024)
                    components["port"]["state"] = "reachable"
                    components["api"]["state"] = "ok"
                    if response.status == 401:
                        components["authorization"]["state"] = "unavailable"
                    elif response.status == 200:
                        doc = json.loads(body)
                        models = doc.get("data")
                        if not isinstance(models, list):
                            raise ValueError("model directory is malformed")
                        components["authorization"]["state"] = "ok" if models else "unavailable"
                except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
                    pass
                finally:
                    if conn is not None:
                        conn.close()
            api = components["api"]["state"]
            authorization = components["authorization"]["state"]
            status = "degraded" if alive else "unavailable"
            if alive and api == "ok" and authorization == "ok":
                status = "ready"
            result = {
                "status": status,
                "components": components,
                "inference": {"state": "not_checked"},
                "duration_ms": max(0, round((self.clock() - started) * 1000)),
            }
            self._cached = (now, result)
            return copy.deepcopy(result)

    def observation(self, gateway, media: Callable[[], dict] | None = None) -> dict:
        """Return readiness plus one coalesced, non-fatal media status."""
        with self._lock:
            now = self.clock()
            if self._observed is not None and now - self._observed[0] < CACHE_SECONDS:
                return copy.deepcopy(self._observed[1])
            result = self.probe(gateway)
            result["media"] = {"state": "not_configured"}
            if media is not None:
                try:
                    status = media()
                    result["media"] = {
                        "state": "ok" if status["reachable"] and status["total"] > 0
                        and status["healthy"] == status["total"] else "degraded",
                        "reachable": bool(status["reachable"]),
                        "healthy": status["healthy"], "total": status["total"],
                    }
                except (OSError, ValueError, TypeError, KeyError, MemoryError):
                    result["media"] = {"state": "unknown"}
            self._observed = (now, result)
            return copy.deepcopy(result)


def register_health_routes(app: Flask, controller, prober: HealthProber) -> None:
    """Health endpoints expose no credentials, inference or account mutations."""
    @app.get("/livez")
    def livez():
        return jsonify(status="ok", component="web"), 200

    @app.get("/healthz")
    def healthz():
        return jsonify(status="ok", component="web"), 200

    @app.get("/readyz")
    def readyz():
        result = prober.observation(controller.gateway,
                                    getattr(controller, "media_status", None))
        return jsonify(result), 200 if result["status"] == "ready" else 503


def check_inference_stream(response, model: str, started: float, deadline: float | None = None):
    """Delegate to the shared strict SSE probe; never called by health endpoints."""
    return probe_inference_stream(response, model, started, deadline)


def probe_inference(host: str, port: int, token: str, model: str) -> dict:
    """Explicit operator action only: this sends one bounded synthetic inference."""
    opener = build_opener(ProxyHandler({}))
    request = Request(
        f"http://{host}:{port}/v1/chat/completions",
        data=json.dumps({
            "model": model, "stream": True, "max_tokens": 16,
            "messages": [{"role": "user", "content": "Reply with exactly WBCC_OK."}],
        }).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    with opener.open(request, timeout=30) as response:
        first, total = check_inference_stream(response, model, started)
    return {"state": "ok", "model": model, "first_token_ms": round(first * 1000),
            "duration_ms": round(total * 1000)}
