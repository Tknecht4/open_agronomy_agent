"""Unit tests for OpenAICompatibleGenerator (httpx streaming, /props, /tokenize, stats)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agronomy_agent.inference.llama_server_manager import LlamaServerManager
from agronomy_agent.inference.openai_backend import OpenAICompatibleGenerator
from agronomy_agent.inference.protocol import LLMBackend, LlamaServerModelSpec
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable
from agronomy_agent.model_prompt_budget import count_prompt_tokens as budget_count_prompt_tokens


def _sse_body(events: list[dict[str, Any] | str]) -> bytes:
    lines: list[str] = []
    for ev in events:
        if isinstance(ev, str):
            lines.append(ev)
        else:
            lines.append(f"data: {json.dumps(ev)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_streaming_sse_tokens_empty_final_choices_and_full_stats() -> None:
    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "default_generation_settings": {"n_ctx": 8192},
                    "modalities": {"vision": True, "audio": False},
                },
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            captured_requests.append(body)
            is_second = len(captured_requests) >= 2
            cache_n = 48 if is_second and body.get("cache_prompt") else 0
            prompt_n = 12 if cache_n else 60
            sse = _sse_body(
                [
                    ": keep-alive",
                    {
                        "id": "chatcmpl-1",
                        "model": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
                        "choices": [{"index": 0, "delta": {"content": "Check "}, "finish_reason": None}],
                    },
                    {
                        "id": "chatcmpl-1",
                        "model": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
                        "choices": [{"index": 0, "delta": {"content": "soil pH."}, "finish_reason": "stop"}],
                    },
                    # Final usage/timings chunk with empty choices: []!
                    {
                        "id": "chatcmpl-1",
                        "model": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 60,
                            "completion_tokens": 2,
                            "total_tokens": 62,
                            "prompt_tokens_details": {"cached_tokens": cache_n},
                        },
                        "timings": {
                            "cache_n": cache_n,
                            "prompt_n": prompt_n,
                            "prompt_ms": 40.0,
                            "prompt_per_second": prompt_n / 0.04,
                            "predicted_n": 2,
                            "predicted_ms": 16.0,
                            "predicted_per_second": 125.0,
                        },
                    },
                    "data: [DONE]",
                ]
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081",
        api_key="test-key",
        max_tokens=256,
        temperature=0.0,
        top_p=0.9,
        top_k=0,
        seed=42,
        prompt_cache_enabled=True,
        http_client=client,
    )
    assert isinstance(gen, LLMBackend)
    assert gen.generation_stats_call_id == 0

    gen.warmup()
    assert gen.context_window_tokens == 8192
    assert gen.supports_vision is True

    tokens_seen: list[dict[str, Any]] = []
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Soybean chlorosis check?"},
    ]
    text1 = gen.generate(messages, on_token=tokens_seen.append)
    assert text1 == "Check soil pH."
    assert [t["text"] for t in tokens_seen] == ["Check ", "soil pH."]
    assert tokens_seen[0]["generation_tokens"] == 1
    assert tokens_seen[1]["generation_tokens"] == 2

    # Verify request payload parameters.
    req1 = captured_requests[0]
    assert req1["stream"] is True
    assert req1["stream_options"] == {"include_usage": True}
    assert req1["seed"] == 42
    assert req1["temperature"] == 0.0
    assert req1["top_p"] == 0.9
    assert req1["top_k"] == 0
    assert req1["max_tokens"] == 256
    assert req1["cache_prompt"] is True
    assert req1["chat_template_kwargs"] == {"enable_thinking": False}

    # Verify full stats contract on call 1 (cache miss).
    stats1 = gen.last_generation_stats
    assert gen.generation_stats_call_id == 1
    assert stats1["generation_stats_call_id"] == 1
    assert stats1["finish_reason"] == "stop"
    assert stats1["prompt_tokens"] == 60
    assert stats1["generation_tokens"] == 2
    assert stats1["cached_prompt_tokens"] == 0
    assert stats1["uncached_prompt_tokens"] == 60
    assert stats1["prompt_tps"] == 1500.0
    assert stats1["generation_tps"] == 125.0
    assert stats1["prompt_tps_basis"] == "llama_server_timings"
    assert stats1["generation_tps_basis"] == "llama_server_timings"
    assert stats1["time_to_first_token_ms"] is not None
    assert stats1["stream_time_to_first_token_ms"] is not None
    assert stats1["decode_ms"] == 16.0
    assert stats1["generation_elapsed_ms"] >= 0.0
    assert stats1["prompt_cache_enabled"] is True
    assert stats1["prompt_cache_hit"] is False
    assert stats1["prompt_cache_status"] == "miss"
    assert stats1["seed_application"]["applied_seed"] == 42
    assert stats1["seed_application"]["status"] == "applied"

    # Mutate max_tokens and run call 2 (cache hit + monotonic call_id == 2).
    gen.max_tokens = 128
    text2 = gen.generate(messages)
    assert text2 == "Check soil pH."
    assert captured_requests[1]["max_tokens"] == 128
    stats2 = gen.last_generation_stats
    assert gen.generation_stats_call_id == 2
    assert stats2["generation_stats_call_id"] == 2
    assert stats2["cached_prompt_tokens"] == 48
    assert stats2["uncached_prompt_tokens"] == 12
    assert stats2["prompt_cache_hit"] is True
    assert stats2["prompt_cache_status"] == "reused_saved_prefix"


def test_eval_mode_disables_cache_prompt_and_preserves_multimodal_messages() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 8192}, "modalities": {"vision": True}})
        if request.url.path == "/v1/chat/completions":
            captured.append(json.loads(request.content.decode("utf-8")))
            sse = _sse_body(
                [
                    {"choices": [{"delta": {"content": "Leaf shows interveinal chlorosis."}, "finish_reason": "stop"}]},
                    {
                        "choices": [],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 5, "total_tokens": 125},
                        "timings": {"cache_n": 0, "prompt_n": 120, "predicted_n": 5, "predicted_per_second": 90.0},
                    },
                    "data: [DONE]",
                ]
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081/v1",
        prompt_cache_enabled=False,
        http_client=client,
    )
    multimodal_messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Describe visible leaf symptoms."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ],
        }
    ]
    out = gen.generate(multimodal_messages)
    assert out == "Leaf shows interveinal chlorosis."
    assert captured[0]["cache_prompt"] is False
    assert captured[0]["messages"] == multimodal_messages
    assert gen.last_generation_stats["prompt_cache_enabled"] is False
    assert gen.last_generation_stats["prompt_cache_status"] == "disabled"
    assert gen.last_generation_stats["cached_prompt_tokens"] == 0


def test_count_prompt_tokens_exact_llama_server_and_external_fallback() -> None:
    # 1. Native llama-server endpoints -> exact tokenizer count
    def llama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 8192}})
        if request.url.path == "/apply-template":
            body = json.loads(request.content.decode("utf-8"))
            assert body["chat_template_kwargs"] == {"enable_thinking": False}
            return httpx.Response(200, json={"prompt": "<bos><start_of_turn>user\nHello<end_of_turn>"})
        if request.url.path == "/tokenize":
            body = json.loads(request.content.decode("utf-8"))
            assert body["parse_special"] is True
            assert body["add_special"] is True
            return httpx.Response(200, json={"tokens": [2, 105, 2364, 107, 4521, 106]})
        return httpx.Response(404)

    gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081",
        http_client=httpx.Client(transport=httpx.MockTransport(llama_handler)),
    )
    msgs = [{"role": "user", "content": "Hello"}]
    assert gen.count_prompt_tokens(msgs) == 6
    count, basis = budget_count_prompt_tokens(msgs, gen)
    assert count == 6
    assert basis == "tokenizer"

    # 2. External endpoint (Ollama/LM Studio) returning 404 for /apply-template and /props -> graceful fallback
    def ollama_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    ext_gen = OpenAICompatibleGenerator(
        "qwen3:4b",
        base_url="http://127.0.0.1:11434/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(ollama_handler)),
    )
    ext_gen.warmup()
    assert ext_gen.context_window_tokens is None
    assert ext_gen.supports_vision is False
    assert ext_gen.count_prompt_tokens(msgs) is None
    est_count, est_basis = budget_count_prompt_tokens(msgs, ext_gen)
    assert est_count > 0
    assert est_basis == "estimated_characters"


def test_set_cache_scope_validation_and_on_token_error_isolation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(404)
        sse = _sse_body(
            [
                {"choices": [{"delta": {"content": "Safe reply."}, "finish_reason": "stop"}]},
                "data: [DONE]",
            ]
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    gen.set_cache_scope("session-123:draft")
    with pytest.raises(ValueError):
        gen.set_cache_scope("")
    with pytest.raises(ValueError):
        gen.set_cache_scope("   ")

    def broken_callback(_event: dict[str, Any]) -> None:
        raise RuntimeError("UI closed")

    result = gen.generate([{"role": "user", "content": "Hi"}], on_token=broken_callback)
    assert result == "Safe reply."
    assert gen.last_generation_stats["cache_scope"] == "session-123:draft"


def test_failed_call_resets_stats_and_missing_model_raises_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGRONOMY_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_LLAMA_SERVER_BIN", raising=False)

    # Managed mode with missing GGUF/binary must raise LocalModelSnapshotUnavailable.
    manager = LlamaServerManager(app_data_dir=tmp_path / "empty-app-data")
    missing_spec = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=tmp_path / "does-not-exist.gguf",
    )
    managed_gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        server_manager=manager,
        model_spec=missing_spec,
    )
    with pytest.raises(LocalModelSnapshotUnavailable):
        managed_gen.warmup()
    with pytest.raises(LocalModelSnapshotUnavailable):
        managed_gen.count_prompt_tokens([{"role": "user", "content": "Hi"}])
    with pytest.raises(LocalModelSnapshotUnavailable):
        managed_gen.generate([{"role": "user", "content": "Hi"}])

    # A failed HTTP generation resets last_generation_stats and does not bump call_id.
    def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(404)
        return httpx.Response(500, text="server error")

    fail_gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081",
        http_client=httpx.Client(transport=httpx.MockTransport(failing_handler)),
    )
    fail_gen.last_generation_stats = {"finish_reason": "stop", "generation_tokens": 99}
    with pytest.raises(RuntimeError, match="host model service unavailable"):
        fail_gen.generate([{"role": "user", "content": "Hi"}])
    assert fail_gen.last_generation_stats == {"finish_reason": None}
    assert fail_gen.generation_stats_call_id == 0


def test_non_streaming_fallback_populates_stats() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "model": "gemma-4-e2b",
                "choices": [{"message": {"content": "Non-stream reply."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 3, "total_tokens": 23},
                "timings": {"cache_n": 0, "prompt_n": 20, "predicted_n": 3, "predicted_per_second": 110.5},
            },
        )

    gen = OpenAICompatibleGenerator(
        "gemma-4-e2b-it",
        base_url="http://127.0.0.1:8081",
        use_stream_generate=False,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    out = gen.generate([{"role": "user", "content": "Ping"}])
    assert out == "Non-stream reply."
    assert gen.last_generation_stats["streamed"] is False
    assert gen.last_generation_stats["finish_reason"] == "stop"
    assert gen.last_generation_stats["generation_tps"] == 110.5
    assert gen.generation_stats_call_id == 1
