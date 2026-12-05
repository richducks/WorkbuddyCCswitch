"""Strict, bounded streaming-inference probe shared by CLI and applications.

This module intentionally has no Flask or project imports. It is invoked only
when the operator explicitly requests an inference check, never by health HTTP
endpoints or background monitors.
"""
from __future__ import annotations

import json
import time


class ProbeValidationError(ValueError):
    pass


def probe_lines(stream, deadline: float | None):
    pending = b""
    received = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("SSE probe deadline expired")
        chunk = stream.read1(8192)
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("SSE probe deadline expired")
        if not chunk:
            if pending:
                yield pending
            return
        received += len(chunk)
        if received > 2 * 1024 * 1024:
            raise ProbeValidationError("SSE probe response exceeded 2 MiB")
        *lines, pending = (pending + chunk).split(b"\n")
        yield from lines


def check_inference_stream(stream, model: str, started: float,
                           deadline: float | None = None) -> tuple[float, float]:
    """Require a matching model, exact marker, stop finish and [DONE]."""
    first = None
    content = []
    finish = None
    reported_model = False
    for line in probe_lines(stream, deadline):
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            if finish != "stop":
                raise ProbeValidationError("SSE did not finish with stop")
            if not reported_model:
                raise ProbeValidationError("SSE did not report a model")
            if first is None or "".join(content).strip() != "WBCC_OK":
                raise ProbeValidationError("SSE reply did not match the probe marker")
            return first, time.monotonic() - started
        event = json.loads(data)
        if not isinstance(event, dict) or "error" in event:
            raise ProbeValidationError("SSE returned an error event")
        if "model" in event:
            if event["model"] != model:
                raise ProbeValidationError("SSE returned an unexpected model")
            reported_model = True
        for choice in event.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if text:
                if first is None:
                    first = time.monotonic() - started
                content.append(text)
            finish = choice.get("finish_reason") or finish
    raise ProbeValidationError("SSE ended without [DONE]")
