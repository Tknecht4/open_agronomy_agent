"""Tests for risk-tiered live SSE token streaming and pre-display holdback."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

from agronomy_agent import local_tools
from agronomy_agent.server import app as app_module
from agronomy_agent.server.app import create_app
from agronomy_agent.server.routers.sessions import _allows_live_token_stream
from agronomy_agent.server.settings import build_settings


def _parse_sse_block(block: str) -> tuple[str, dict[str, Any]] | None:
    event_name = ""
    data_lines: list[str] = []
    for line in block.splitlines():
        if line.startswith("event:"):
            event_name = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").strip())
    if not event_name or not data_lines:
        return None
    return event_name, json.loads("\n".join(data_lines))


async def _stream_asgi_sse(
    app: Any,
    path: str,
    payload: dict[str, Any],
    on_event: Callable[[str, dict[str, Any]], None],
) -> tuple[int, list[tuple[str, dict[str, Any]]]]:
    """Invoke the FastAPI ASGI app directly so every yielded SSE chunk arrives unbuffered."""
    body = json.dumps(payload).encode("utf-8")
    sent_request = False
    response_complete = asyncio.Event()
    status_code = 0
    buffer = ""
    events: list[tuple[str, dict[str, Any]]] = []

    async def receive() -> dict[str, Any]:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": body, "more_body": False}
        await response_complete.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code, buffer
        msg_type = message["type"]
        if msg_type == "http.response.start":
            status_code = int(message["status"])
        elif msg_type == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                buffer += chunk.decode("utf-8")
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    parsed = _parse_sse_block(block)
                    if parsed is not None:
                        events.append(parsed)
                        on_event(parsed[0], parsed[1])
            if not message.get("more_body", False):
                response_complete.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1:8000"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    await app(scope, receive, send)
    if buffer.strip():
        parsed = _parse_sse_block(buffer)
        if parsed is not None:
            events.append(parsed)
            on_event(parsed[0], parsed[1])
    return status_code, events


def _make_app_and_session(tmp_path: Path) -> tuple[Any, str]:
    settings = build_settings(
        db_path=str(tmp_path / "live_stream.sqlite3"),
        artifact_root=str(tmp_path / "artifacts"),
        network_mode="offline",
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    created = client.post(
        "/api/sessions",
        json={"title": "live stream test", "consent": {"store_traces": True}},
    )
    assert created.status_code == 200
    return app, str(created.json()["session_id"])


def test_allows_live_token_stream_risk_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    allowed_low, low_route = _allows_live_token_stream("Explain soil pH.")
    assert allowed_low is True
    assert low_route["risk_level"] == "low"

    allowed_med, med_route = _allows_live_token_stream("What is the exact nitrogen rate to apply to my corn field?")
    assert allowed_med is True
    assert med_route["risk_level"] == "medium"

    allowed_reg, reg_route = _allows_live_token_stream(
        "What herbicide rate of Roundup WeatherMAX should I spray on soybean?"
    )
    assert allowed_reg is False
    assert reg_route["risk_level"] == "regulated"
    assert reg_route["question_type"] == "product_label"

    monkeypatch.setattr(
        local_tools,
        "route_question",
        lambda _q: {"route": {"risk_level": "high", "question_type": "field_data"}},
    )
    assert _allows_live_token_stream("Synthetic high risk question")[0] is False

    monkeypatch.setattr(
        local_tools,
        "route_question",
        lambda _q: {"route": {"risk_level": "low", "question_type": "product_label"}},
    )
    assert _allows_live_token_stream("Synthetic product label question")[0] is False

    monkeypatch.setattr(
        local_tools,
        "route_question",
        lambda _q: {"route": {"risk_level": "unknown", "question_type": "general"}},
    )
    assert _allows_live_token_stream("Unknown risk must fail closed")[0] is False

    monkeypatch.setattr(
        local_tools,
        "route_question",
        lambda _q: (_ for _ in ()).throw(RuntimeError("router failure")),
    )
    assert _allows_live_token_stream("Router error must fail closed")[0] is False


@pytest.mark.parametrize(
    ("question", "expected_risk"),
    [
        ("Explain soil pH.", "low"),
        ("What is the exact nitrogen rate to apply to my corn field?", "medium"),
    ],
)
def test_low_and_medium_risk_turns_stream_tokens_live_without_duplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    expected_risk: str,
) -> None:
    assert local_tools.route_question(question)["route"]["risk_level"] == expected_risk
    first_received = threading.Event()
    second_received = threading.Event()
    turn_finished = threading.Event()

    def fake_run_turn(**kwargs: Any) -> dict[str, Any]:
        profiler = kwargs.get("profiler")
        cb = getattr(profiler, "on_token_progress", None)
        assert callable(cb)
        cb({"text": "First live chunk. ", "generation_tokens": 1, "generation_tps": 42.0})
        assert first_received.wait(timeout=5.0), "client never received first live token before run_turn finished"
        cb({"text": "Second live chunk.", "generation_tokens": 16, "generation_tps": 45.5})
        assert second_received.wait(timeout=5.0), "client never received second live token before run_turn finished"
        turn_finished.set()
        return {
            "turn_id": "turn-live-clean",
            "turn": {
                "turn_id": "turn-live-clean",
                "answer": "First live chunk. Second live chunk.",
                "trace": {"metadata": {}},
            },
        }

    monkeypatch.setattr(app_module, "run_turn", fake_run_turn)
    app, session_id = _make_app_and_session(tmp_path)
    live_before_finish: list[str] = []

    def on_event(event_name: str, payload: dict[str, Any]) -> None:
        if event_name == "generation.token" and not turn_finished.is_set():
            live_before_finish.append(str(payload.get("token") or ""))
            if len(live_before_finish) == 1:
                first_received.set()
            elif len(live_before_finish) == 2:
                second_received.set()

    status_code, events = asyncio.run(
        _stream_asgi_sse(
            app,
            f"/api/sessions/{session_id}/turns/stream",
            {"message": question, "mode": "agronomic_rag"},
            on_event,
        )
    )
    assert status_code == 200
    assert live_before_finish == ["First live chunk. ", "Second live chunk."]
    token_chunks = [payload["token"] for name, payload in events if name == "generation.token"]
    assert "".join(token_chunks) == "First live chunk. Second live chunk."
    assert not any(name == "answer.replaced" for name, _ in events)
    completed = [payload for name, payload in events if name == "answer.completed"]
    assert len(completed) == 1
    assert completed[0]["turn"]["answer"] == "First live chunk. Second live chunk."
    progress_labels = [payload.get("label") for name, payload in events if name == "progress.step"]
    assert "Generating answer locally (1 tokens · 42.0 tok/s)" in progress_labels
    assert "Generating answer locally (16 tokens · 45.5 tok/s)" in progress_labels


def test_low_risk_turn_emits_answer_replaced_when_verifier_modifies_streamed_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow_finish = threading.Event()
    turn_finished = threading.Event()

    def fake_run_turn(**kwargs: Any) -> dict[str, Any]:
        profiler = kwargs.get("profiler")
        cb = getattr(profiler, "on_token_progress", None)
        assert callable(cb)
        cb({"text": "Draft sentence with extra claim.", "generation_tokens": 1, "generation_tps": 38.0})
        assert allow_finish.wait(timeout=5.0), "client never received draft token before run_turn finished"
        turn_finished.set()
        return {
            "turn_id": "turn-live-replaced",
            "turn": {
                "turn_id": "turn-live-replaced",
                "answer": "Verified clean soil pH guidance.",
                "trace": {"metadata": {}},
            },
        }

    monkeypatch.setattr(app_module, "run_turn", fake_run_turn)
    app, session_id = _make_app_and_session(tmp_path)
    live_before_finish: list[str] = []

    def on_event(event_name: str, payload: dict[str, Any]) -> None:
        if event_name == "generation.token" and not turn_finished.is_set():
            live_before_finish.append(str(payload.get("token") or ""))
            allow_finish.set()

    status_code, events = asyncio.run(
        _stream_asgi_sse(
            app,
            f"/api/sessions/{session_id}/turns/stream",
            {"message": "Explain soil pH.", "mode": "agronomic_rag"},
            on_event,
        )
    )
    assert status_code == 200
    assert live_before_finish == ["Draft sentence with extra claim."]
    token_chunks = [payload["token"] for name, payload in events if name == "generation.token"]
    assert token_chunks == ["Draft sentence with extra claim."]
    replaced = [payload for name, payload in events if name == "answer.replaced"]
    assert len(replaced) == 1
    assert replaced[0]["answer"] == "Verified clean soil pH guidance."
    assert replaced[0]["turn_id"] == "turn-live-replaced"
    completed = [payload for name, payload in events if name == "answer.completed"]
    assert len(completed) == 1
    assert completed[0]["turn"]["answer"] == "Verified clean soil pH guidance."


@pytest.mark.parametrize(
    ("question", "forced_route"),
    [
        ("What herbicide rate of Roundup WeatherMAX should I spray on soybean?", None),
        (
            "Explain recordkeeping requirements for pesticide applications.",
            {"risk_level": "high", "question_type": "field_data"},
        ),
    ],
)
def test_high_and_regulated_turns_hold_back_draft_tokens_until_verification_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    forced_route: dict[str, str] | None,
) -> None:
    if forced_route is not None:
        monkeypatch.setattr(local_tools, "route_question", lambda _q: {"route": dict(forced_route)})

    allow_finish = threading.Event()
    verification_finished = threading.Event()
    unverified_draft = "UNVERIFIED_DRAFT_RATE_99_L_PER_HA"
    verified_answer = "Verify the exact product registration and current label before any application."

    def fake_run_turn(**kwargs: Any) -> dict[str, Any]:
        profiler = kwargs.get("profiler")
        cb = getattr(profiler, "on_token_progress", None)
        assert callable(cb)
        with profiler.span("model.decode_stream"):
            cb({"text": unverified_draft, "generation_tokens": 1, "generation_tps": 36.0})
            assert allow_finish.wait(timeout=5.0), "client never received progress counter while turn was running"
            cb({"text": " more unsafe text", "generation_tokens": 16, "generation_tps": 39.0})
        with profiler.span("model.decode_stream", metadata={"phase": "evidence_verification"}):
            verification_finished.set()
        return {
            "turn_id": "turn-held-back",
            "turn": {
                "turn_id": "turn-held-back",
                "answer": verified_answer,
                "trace": {"metadata": {}},
            },
        }

    monkeypatch.setattr(app_module, "run_turn", fake_run_turn)
    app, session_id = _make_app_and_session(tmp_path)
    tokens_before_verification: list[str] = []

    def on_event(event_name: str, payload: dict[str, Any]) -> None:
        if event_name == "generation.token" and not verification_finished.is_set():
            tokens_before_verification.append(str(payload.get("token") or ""))
        if (
            event_name == "progress.step"
            and payload.get("tokens_generated") == 1
            and not allow_finish.is_set()
        ):
            assert tokens_before_verification == []
            allow_finish.set()

    status_code, events = asyncio.run(
        _stream_asgi_sse(
            app,
            f"/api/sessions/{session_id}/turns/stream",
            {"message": question, "mode": "agronomic_rag"},
            on_event,
        )
    )
    assert status_code == 200
    assert tokens_before_verification == []
    serialized = json.dumps(events)
    assert unverified_draft not in serialized
    assert "more unsafe text" not in serialized

    token_chunks = [payload["token"] for name, payload in events if name == "generation.token"]
    assert "".join(token_chunks) == verified_answer
    assert not any(name == "answer.replaced" for name, _ in events)

    progress_labels = [str(payload.get("label") or "") for name, payload in events if name == "progress.step"]
    assert "Generating answer locally (1 tokens · 36.0 tok/s)" in progress_labels
    assert any("Verifying safety and evidence" in label for label in progress_labels)
    completed = [payload for name, payload in events if name == "answer.completed"]
    assert len(completed) == 1
    assert completed[0]["turn"]["answer"] == verified_answer
