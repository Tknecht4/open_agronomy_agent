"""Structured local HTTP access logging helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any

from fastapi import Request

ACCESS_LOGGER_NAME = "agronomy_agent.server.access"
ACCESS_LOGGER = logging.getLogger(ACCESS_LOGGER_NAME)
TRACEPARENT_RE = re.compile(r"^[\da-f]{2}-([\da-f]{32})-[\da-f]{16}-[\da-f]{2}$")


def request_actor(request: Request) -> dict[str, str]:
    authorization = request.headers.get("authorization", "").strip()
    if authorization:
        return {"actor_type": "bearer", "actor_hash": _stable_hash(authorization)}
    email = request.headers.get("x-agronomy-user-email", "").strip().lower()
    if email:
        return {"actor_type": "local_dev_email", "actor_hash": _stable_hash(email)}
    client_host = request.client.host if request.client else "unknown"
    return {"actor_type": "client_host", "actor_hash": _stable_hash(client_host)}


def request_id(request: Request) -> str:
    supplied = request.headers.get("x-request-id", "").strip()
    return supplied[:128] if supplied else uuid.uuid4().hex


def request_trace_id(request: Request) -> str | None:
    traceparent = request.headers.get("traceparent", "").strip().lower()
    match = TRACEPARENT_RE.match(traceparent)
    return match.group(1) if match else None


def log_request(
    *,
    request: Request,
    request_id_value: str,
    status_code: int,
    started_at: float,
    error_type: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "event": "http_request",
        "request_id": request_id_value,
        "method": request.method,
        "path": request.url.path,
        "status_code": status_code,
        "duration_ms": round((time.perf_counter() - started_at) * 1000, 3),
        **request_actor(request),
    }
    if request.query_params:
        payload["query_keys"] = sorted(request.query_params.keys())
    trace_id = request_trace_id(request)
    if trace_id:
        payload["trace_id"] = trace_id
    if error_type:
        payload["error_type"] = error_type
    level = logging.WARNING if status_code >= 400 else logging.INFO
    ACCESS_LOGGER.log(level, json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
