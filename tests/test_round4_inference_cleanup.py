"""Regression tests for Round 4 safe inference, streaming, and dead-code cleanup."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agronomy_agent import agent
from agronomy_agent.agno_runtime.local_index import RetrievedDoc
from agronomy_agent.server.app import create_app
from agronomy_agent.server.settings import build_settings
from agronomy_agent.server.schemas import CreateTurnRequest
from agronomy_agent.server.services import answer_renderer, chat_service
from agronomy_agent.server.services.answer_renderer import render_structured_answer
from agronomy_agent.server.storage.db import TraceStore


class _CountingTokenizer:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        *,
        tokenize: bool,
        **_: Any,
    ) -> Any:
        self.calls.append(bool(tokenize))
        text = "|".join(f"{item['role']}:{item['content']}" for item in messages) + "|assistant:"
        return list(text.encode()) if tokenize else text

    def encode(self, text: str, *, add_special_tokens: bool = False) -> list[int]:
        return list(text.encode())


def test_create_turn_request_default_max_tokens_matches_model_yaml() -> None:
    req = CreateTurnRequest(message="How does soil pH affect phosphorus availability?", mode="agronomic_rag")
    assert req.max_tokens == 640


def test_extract_caveats_does_not_spam_low_risk_answers_mentioning_local_or_region() -> None:
    low_risk = render_structured_answer(
        "Soil texture varies across local landscapes and each region has different drainage behavior.",
        trace={
            "route": {"question_type": "general", "risk_level": "low"},
            "retrieved_docs": [{"doc_id": "d1", "title": "Soil guide", "source": "Extension"}],
            "metadata": {"answer_policy_profile": "general_agronomy"},
        },
        question="How does soil texture affect drainage across regions?",
    )
    assert "Local rules, weather, and field conditions still need verification." not in low_risk.caveats

    regulated = render_structured_answer(
        "Check local rules and jurisdiction requirements before applying any regulated input.",
        trace={
            "route": {"question_type": "product_label", "risk_level": "regulated"},
            "retrieved_docs": [{"doc_id": "d1", "title": "Label guide", "source": "Extension"}],
            "metadata": {"answer_policy_profile": "general_agronomy"},
        },
        question="What are the local rules for this pesticide?",
    )
    assert "Local rules, weather, and field conditions still need verification." in regulated.caveats


def test_safety_postconditions_run_once_in_chat_service_and_remain_fail_closed_direct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    direct = render_structured_answer(
        "Apply 2 L/ha of Zedrin immediately.",
        trace={"route": {"question_type": "product_label", "risk_level": "regulated"}},
        question="Explain how herbicide modes of action work in canola.",
    )
    assert "2 L/ha" not in direct.answer

    calls: list[str] = []
    real_enforce = chat_service.enforce_answer_safety_postconditions

    def counting_enforce(answer_text: str, *, question: str | None = None, route: Any | None = None) -> str:
        calls.append(answer_text)
        return real_enforce(answer_text, question=question, route=route)

    monkeypatch.setattr(chat_service, "enforce_answer_safety_postconditions", counting_enforce)
    monkeypatch.setattr("agronomy_agent.answer_safety.enforce_answer_safety_postconditions", counting_enforce)

    class _StubBackend:
        model_id = "stub/model"
        max_tokens = 640

        def generate(self, messages: list[dict[str, str]]) -> str:
            return "Phosphorus availability generally peaks near neutral soil pH around 6.0 to 7.0."

    store = TraceStore(tmp_path / "trace.sqlite3")
    settings = build_settings(db_path=str(tmp_path / "trace.sqlite3"), network_mode="offline")
    session = store.create_session(title="test", consent={"store_traces": True}, context={})
    chat_service._run_turn_impl(
        store=store,
        settings=settings,
        session_id=session["session_id"],
        message="How does soil pH affect phosphorus availability?",
        mode="agronomic_rag",
        model_id="stub/model",
        rag_config="configs/rag.yaml",
        max_tokens=640,
        trace_options={},
        generation_backend=_StubBackend(),
        document_retrieval_enabled=False,
        graph_retrieval_enabled=False,
        typed_tools_enabled=False,
        risk_intervention_enabled=False,
        verifier_enabled=False,
    )
    assert len(calls) == 1


def test_mlx_generate_tokenizes_once_and_emits_on_token_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    core = types.ModuleType("mlx.core")
    core.random = types.SimpleNamespace(seed=lambda _: None)  # type: ignore[attr-defined]
    mlx = types.ModuleType("mlx")
    mlx.core = core  # type: ignore[attr-defined]
    mlx_lm = types.ModuleType("mlx_lm")
    mlx_lm.generate = lambda *_a, **_k: "unused"  # type: ignore[attr-defined]
    mlx_lm.stream_generate = lambda *_a, **_k: iter(  # type: ignore[attr-defined]
        [
            types.SimpleNamespace(text="Soil ", generation_tokens=1, generation_tps=25.0, finish_reason=None),
            types.SimpleNamespace(text="structure.", generation_tokens=2, generation_tps=32.5, finish_reason="stop"),
        ]
    )
    sampler = types.ModuleType("mlx_lm.sample_utils")
    sampler.make_sampler = lambda **_k: None  # type: ignore[attr-defined]
    for name, mod in (
        ("mlx", mlx),
        ("mlx.core", core),
        ("mlx_lm", mlx_lm),
        ("mlx_lm.sample_utils", sampler),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    tokenizer = _CountingTokenizer()
    generator = agent.MLXGenerator("fixture/model", use_stream_generate=True, prompt_cache_enabled=False)
    generator._model = object()
    generator._tokenizer = tokenizer

    events: list[dict[str, Any]] = []
    output = generator._generate_on_mlx_thread(
        [{"role": "user", "content": "Explain soil structure."}],
        on_token=events.append,
    )
    assert output == "Soil structure."
    assert tokenizer.calls == [True]
    assert [e["generation_tokens"] for e in events] == [1, 2]
    assert events[-1]["generation_tps"] == 32.5


def test_mlx_verifier_reuses_loaded_generator_when_model_ids_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[str] = []

    class _FakeMLX(agent.MLXGenerator):
        def __init__(self, model_id: str) -> None:
            super().__init__(model_id)
            self.calls = 0

        def count_prompt_tokens(self, messages: list[dict[str, str]]) -> int:
            return sum(len(str(item.get("content") or "").split()) + 4 for item in messages)

        def generate(self, messages: list[dict[str, str]], *, on_token: Any = None) -> str:
            self.calls += 1
            return "Phosphorus availability is affected by soil pH and root contact."

    def build(model_id: str, *_args: Any, **_kwargs: Any) -> _FakeMLX:
        built.append(model_id)
        return _FakeMLX(model_id)

    seen_editors: list[Any] = []

    def fake_verify(answer: str, *, editor: Any, **kwargs: Any) -> Any:
        seen_editors.append(editor)
        assert editor.max_tokens == kwargs["editor_max_tokens"]
        return types.SimpleNamespace(
            answer=answer,
            triggered=False,
            rewrite_accepted=False,
            editor_output=None,
            draft_assessment=types.SimpleNamespace(reasons=[]),
            as_record=lambda: {"triggered": False, "rewrite_accepted": False, "status": "passed"},
        )

    monkeypatch.setattr(chat_service, "_build_mlx_generator", build)
    monkeypatch.setattr(chat_service, "verify_answer", fake_verify)

    store = TraceStore(tmp_path / "reuse.sqlite3")
    settings = build_settings(db_path=str(tmp_path / "reuse.sqlite3"), network_mode="offline")
    session = store.create_session(title="reuse", consent={"store_traces": True}, context={})
    chat_service._run_turn_impl(
        store=store,
        settings=settings,
        session_id=session["session_id"],
        message="How does soil pH affect phosphorus?",
        mode="agronomic_rag",
        model_id="mlx-community/gemma-4-e2b-it-4bit",
        rag_config="configs/rag.yaml",
        max_tokens=640,
        trace_options={},
        document_retrieval_enabled=False,
        graph_retrieval_enabled=False,
        typed_tools_enabled=False,
        risk_intervention_enabled=False,
        verifier_enabled=True,
    )
    assert built == ["mlx-community/gemma-4-e2b-it-4bit"]
    assert len(seen_editors) == 1
    assert seen_editors[0].max_tokens == 640


def test_build_context_deduplicates_identical_bm25_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    search_calls: list[tuple[str, tuple[Any, ...]]] = []

    class _CountingRetriever:
        def search(self, query: str, **kwargs: Any) -> list[RetrievedDoc]:
            search_calls.append((query, tuple(sorted(kwargs.items()))))
            return [
                RetrievedDoc(
                    doc_id="doc-1",
                    title="Soil pH guide",
                    text="Soil pH influences phosphorus availability.",
                    source="Extension",
                    source_id="ext_soil_ph",
                    source_type="applied_guidance",
                    score=1.0,
                    tags=(),
                    namespaces=(),
                    allowed_roles=(),
                    jurisdictions=(),
                    languages=("en",),
                )
            ]

    from dataclasses import replace

    resources = agent.load_agent_resources("configs/rag.yaml")
    counting_retriever = _CountingRetriever()
    patched_resources = replace(
        resources,
        retriever=counting_retriever,
        private_retriever=None,
        on_demand_releases=(),
        corpus_bundle_version="test-bm25-dedup",
    )
    monkeypatch.setattr(
        agent,
        "_search_agno",
        lambda **_kwargs: (agent._EmptyAgnoSearchResult(), "bypass", {}),
    )
    agent.build_context(
        "How does soil pH affect phosphorus availability?",
        resources=patched_resources,  # type: ignore[arg-type]
        use_context_cache=False,
        use_search_cache=False,
        graph_retrieval_enabled=False,
    )
    normalized_keys = [
        (" ".join(q.strip().lower().split()), kwargs)
        for q, kwargs in search_calls
    ]
    assert len(normalized_keys) == len(set(normalized_keys))


def test_field_context_prompt_does_not_duplicate_compiled_metadata() -> None:
    field = {
        "crop": "canola",
        "region": "Alberta",
        "jurisdiction": "Alberta",
        "concern": "patchy emergence",
        "geometry_summary": "160 acre polygon",
    }
    prompt = chat_service._append_field_context_prompt(
        "base",
        field,
        exclude_compiled_fields=True,
        exclude_compiled_intersections=True,
    )
    assert prompt == "base"


def test_streaming_turn_emits_live_token_progress_without_artificial_delay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agronomy_agent.server.app as app_module

    def fake_run_turn(**kwargs: Any) -> dict[str, Any]:
        profiler = kwargs.get("profiler")
        cb = getattr(profiler, "on_token_progress", None)
        assert callable(cb)
        cb({"text": "Hello", "generation_tokens": 1, "generation_tps": 40.0})
        cb({"text": " world", "generation_tokens": 16, "generation_tps": 42.5})
        return {
            "turn_id": "turn-1",
            "turn": {
                "turn_id": "turn-1",
                "answer": "Verified soil guidance answer.",
                "trace": {"metadata": {}},
            },
        }

    monkeypatch.setattr(app_module, "run_turn", fake_run_turn)
    settings = build_settings(db_path=str(tmp_path / "stream.sqlite3"), network_mode="offline")
    app = create_app(settings=settings)
    client = TestClient(app)
    created = client.post(
        "/api/sessions",
        json={"title": "stream test", "consent": {"store_traces": True}},
    ).json()
    session_id = created["session_id"]

    with client.stream(
        "POST",
        f"/api/sessions/{session_id}/turns/stream",
        json={"message": "Explain soil pH.", "mode": "agronomic_rag"},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())

    import json as _json

    progress_payloads: list[dict[str, Any]] = []
    event_names: list[str] = []
    current_event = ""
    for line in body.splitlines():
        if line.startswith("event: "):
            current_event = line.removeprefix("event: ").strip()
            event_names.append(current_event)
        elif line.startswith("data: ") and current_event == "progress.step":
            progress_payloads.append(_json.loads(line.removeprefix("data: ")))

    labels = [item.get("label") for item in progress_payloads]
    assert "Generating answer locally (1 tokens · 40.0 tok/s)" in labels
    assert "Generating answer locally (16 tokens · 42.5 tok/s)" in labels
    live_events = [item for item in progress_payloads if item.get("tokens_generated")]
    assert [(e["tokens_generated"], e["tokens_per_second"]) for e in live_events] == [
        (1, 40.0),
        (16, 42.5),
    ]
    assert "generation.token" in event_names
    assert "answer.completed" in event_names
