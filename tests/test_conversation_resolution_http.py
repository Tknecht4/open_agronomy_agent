from __future__ import annotations

from fastapi.testclient import TestClient

from agronomy_agent.server.app import create_app
from agronomy_agent.server.settings import build_settings


OWNER = {"X-Agronomy-User-Email": "continuity-owner@example.test"}


class StubGenerator:
    measured_capability_profile = "balanced"

    def generate(self, messages):  # noqa: ANN001, ANN201
        return "Please restate the complete request."


def test_contiguous_session_turns_resolve_numeric_followup(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    settings = build_settings(
        db_path=tmp_path / "trace.sqlite3",
        artifact_root=tmp_path / "artifacts",
        allow_model_id_override=True,
        network_mode="offline",
    )
    client = TestClient(create_app(settings), raise_server_exceptions=False)
    created = client.post(
        "/api/sessions",
        headers=OWNER,
        json={"title": "Conversions", "consent": {}, "context": {"field_conversation_key": "general"}},
    )
    assert created.status_code == 200, created.text
    session_id = created.json()["session_id"]
    monkeypatch.setattr(
        "agronomy_agent.server.services.chat_service._build_mlx_generator",
        lambda *_args, **_kwargs: StubGenerator(),
    )

    for question, answer in (
        ("Convert 100 lb/ac to kg/ha", "112.085 kg/ha"),
        ("What about 200 instead?", "224.17 kg/ha"),
    ):
        response = client.post(
            f"/api/sessions/{session_id}/turns",
            headers=OWNER,
            json={"message": question, "mode": "agronomic_rag"},
        )
        assert response.status_code == 200, response.text
        assert answer in response.json()["turn"]["answer"]

    last = client.app.state.trace_store.get_recent_session_turns(session_id, limit=1)[0]
    resolution = client.app.state.trace_store.get_turn(last["turn_id"])["trace"]["metadata"]["conversation_resolution"]
    assert resolution["status"] == "resolved_unique_user_number"
    assert resolution["effective_question"] == "Convert 200 lb/ac to kg/ha"


def test_failed_session_turn_does_not_persist_partial_turn_or_corrupt_followup(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    settings = build_settings(
        db_path=tmp_path / "trace.sqlite3",
        artifact_root=tmp_path / "artifacts",
        allow_model_id_override=True,
        network_mode="offline",
    )
    client = TestClient(create_app(settings), raise_server_exceptions=False)
    created = client.post(
        "/api/sessions",
        headers=OWNER,
        json={"title": "Conversions", "consent": {}, "context": {"field_conversation_key": "general"}},
    )
    assert created.status_code == 200, created.text
    session_id = created.json()["session_id"]

    monkeypatch.setattr(
        "agronomy_agent.server.services.chat_service._build_mlx_generator",
        lambda *_args, **_kwargs: StubGenerator(),
    )

    def ask(question: str):  # noqa: ANN202
        return client.post(
            f"/api/sessions/{session_id}/turns",
            headers=OWNER,
            json={"message": question, "mode": "agronomic_rag"},
        )

    first = ask("Convert 100 lb/ac to kg/ha")
    assert first.status_code == 200, first.text
    assert "112.085 kg/ha" in first.json()["turn"]["answer"]

    with monkeypatch.context() as patch:
        def fail_turn(**_kwargs):  # noqa: ANN202
            raise RuntimeError("controlled failure")

        patch.setattr("agronomy_agent.server.app.run_turn", fail_turn)
        failed = ask("Now, how is my canola doing?")
    assert failed.status_code == 500

    store = client.app.state.trace_store
    assert store.count_session_turns(session_id) == 1

    explicit = ask("Convert 150 lb/ac to kg/ha")
    assert explicit.status_code == 200, explicit.text
    recovered = client.post(
        f"/api/sessions/{session_id}/turns/stream",
        headers=OWNER,
        json={"message": "What about 200 instead?", "mode": "agronomic_rag"},
    )
    assert recovered.status_code == 200, recovered.text
    assert "224.17 kg/ha" in recovered.text
    latest = store.get_recent_session_turns(session_id, limit=1)[0]
    recovered_resolution = store.get_turn(latest["turn_id"])["trace"]["metadata"]["conversation_resolution"]
    assert recovered_resolution["status"] == "resolved_unique_user_number"
    assert recovered_resolution["effective_question"] == "Convert 200 lb/ac to kg/ha"
