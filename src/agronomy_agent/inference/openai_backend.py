"""httpx-based OpenAI-compatible & native llama-server streaming inference backend."""

from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Any, Callable

import httpx

from agronomy_agent.inference.llama_server_manager import (
    LlamaServerManager,
    ServerHandle,
    resolve_external_llm_api_key,
    resolve_external_llm_base_url,
)
from agronomy_agent.inference.protocol import LlamaServerModelSpec
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable
from agronomy_agent.model_identity import bind_response_identity, model_identity_contract


def _normalize_server_urls(base_url: str) -> tuple[str, str]:
    """Return ``(server_root_url, chat_completions_url)`` from any OpenAI-style base URL."""

    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("base_url must be non-empty")
    if cleaned.endswith("/v1/chat/completions"):
        root = cleaned[: -len("/v1/chat/completions")]
        return root, cleaned
    if cleaned.endswith("/chat/completions"):
        root = cleaned[: -len("/chat/completions")]
        return root, cleaned
    if cleaned.endswith("/v1"):
        root = cleaned[: -len("/v1")]
        return root, f"{cleaned}/chat/completions"
    return cleaned, f"{cleaned}/v1/chat/completions"


class OpenAICompatibleGenerator:
    """Streaming httpx LLM backend for managed ``llama-server`` and external OpenAI servers."""

    def __init__(
        self,
        model_id: str,
        *,
        base_url: str | None = None,
        request_model_id: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 180.0,
        max_tokens: int = 640,
        temperature: float = 0.0,
        top_p: float = 0.9,
        top_k: int = 0,
        seed: int | None = 42,
        use_stream_generate: bool = True,
        prompt_cache_enabled: bool = True,
        suppress_thinking: bool = True,
        model_revision: str | None = None,
        model_config_path: str | Path | None = None,
        identity_receipt_path: str | Path | None = None,
        identity_required: bool = False,
        server_manager: LlamaServerManager | None = None,
        model_spec: LlamaServerModelSpec | None = None,
        context_size: int | None = None,
        n_gpu_layers: int | None = None,
        parallel_slots: int = 1,
        cache_mode: str | None = None,
        cache_reuse: int = 256,
        batch_size: int | None = None,
        ubatch_size: int | None = None,
        allow_mtp_in_eval: bool = False,
        http_client: httpx.Client | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than 0")

        resolved_external = resolve_external_llm_base_url(base_url)
        if resolved_external is None and server_manager is None:
            raise ValueError(
                "Either base_url (or AGRONOMY_LLM_BASE_URL) or server_manager must be provided"
            )
        if server_manager is not None and resolved_external is None and model_spec is None:
            raise ValueError("model_spec is required when using a managed LlamaServerManager")

        self.model_id = str(model_id)
        self.request_model_id = (request_model_id or self.model_id or "default_model").strip() or "default_model"
        self.model_revision = str(model_revision or (model_spec.model_revision if model_spec else "") or "").strip() or None
        self.timeout_seconds = float(timeout_seconds)
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.top_p = float(top_p)
        self.top_k = int(top_k)
        self.seed = int(seed) if seed is not None else None
        self.use_stream_generate = bool(use_stream_generate)
        self.prompt_cache_enabled = bool(prompt_cache_enabled)
        self.suppress_thinking = bool(suppress_thinking)

        self._server_manager = server_manager
        self._model_spec = model_spec
        self._context_size = context_size
        self._n_gpu_layers = n_gpu_layers
        self._parallel_slots = int(parallel_slots)
        self._cache_mode = cache_mode or ("interactive" if self.prompt_cache_enabled else "eval")
        self._cache_reuse = int(cache_reuse)
        self._batch_size = batch_size
        self._ubatch_size = ubatch_size
        self._allow_mtp_in_eval = bool(allow_mtp_in_eval)
        self._model_config_path = model_config_path
        self._identity_receipt_path = identity_receipt_path
        self._identity_required = bool(identity_required)

        self._explicit_base_url = resolved_external
        self._explicit_api_key = resolve_external_llm_api_key(api_key)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(
                connect=10.0,
                read=self.timeout_seconds,
                write=30.0,
                pool=10.0,
            )
        )

        self._context_window_tokens: int | None = None
        self._supports_vision: bool = False
        self._props_loaded: bool = False
        self._cache_scope: str = "unscoped"
        self._call_id_lock = Lock()
        self.generation_stats_call_id: int = 0
        self.last_generation_stats: dict[str, Any] = {}

        if self._explicit_base_url is not None:
            self._root_url, self._chat_endpoint = _normalize_server_urls(self._explicit_base_url)
            self.base_url = self._explicit_base_url
            self.api_key = self._explicit_api_key
            self.model_identity = model_identity_contract(
                model_id=self.model_id,
                model_revision=self.model_revision,
                backend="openai_compatible_http",
                model_config_path=self._model_config_path,
                request_model_id=self.request_model_id,
                endpoint=self._chat_endpoint,
                receipt_path=self._identity_receipt_path,
                identity_required=self._identity_required,
            )
        else:
            self._root_url = ""
            self._chat_endpoint = ""
            self.base_url = ""
            self.api_key = None
            self.model_identity = {
                "schema_version": "open_agronomy_agent.model_identity_contract.v1",
                "status": "pending_launch",
                "identity_required": self._identity_required,
                "configured_model_id": self.model_id,
                "configured_model_revision": self.model_revision,
                "backend": "llama_server_local",
                "request_model_id": self.request_model_id,
                "response_model_id": None,
                "verification_errors": [],
            }

    @property
    def endpoint(self) -> str:
        return self._chat_endpoint

    @property
    def context_window_tokens(self) -> int | None:
        """Native context window discovered from ``GET /props`` (``n_ctx``), or None."""

        return self._context_window_tokens

    @property
    def supports_vision(self) -> bool:
        """True when ``GET /props`` advertises ``modalities.vision == True``."""

        return self._supports_vision

    def set_cache_scope(self, scope: str) -> None:
        """Validate and record the logical cache scope for subsequent requests."""

        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("cache scope must be a non-empty string")
        self._cache_scope = scope

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self, api_key: str | None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _ensure_connection(self) -> tuple[str, str, str | None, bool]:
        """Ensure backend connection is live; returns ``(root_url, chat_endpoint, api_key, is_managed)``."""

        if self._server_manager is not None:
            handle: ServerHandle = self._server_manager.ensure_running(
                self._model_spec,
                context_size=self._context_size,
                n_gpu_layers=self._n_gpu_layers,
                parallel_slots=self._parallel_slots,
                cache_mode=self._cache_mode,
                cache_reuse=self._cache_reuse,
                batch_size=self._batch_size,
                ubatch_size=self._ubatch_size,
                allow_mtp_in_eval=self._allow_mtp_in_eval,
            )
            root_url, chat_endpoint = _normalize_server_urls(handle.base_url)
            endpoint_changed = root_url != self._root_url
            self._root_url = root_url
            self._chat_endpoint = chat_endpoint
            self.base_url = handle.base_url
            self.api_key = handle.api_key
            if endpoint_changed:
                self._props_loaded = False
            if handle.is_managed:
                self._sync_managed_identity()
            return root_url, chat_endpoint, handle.api_key, handle.is_managed

        if not self._root_url or not self._chat_endpoint:
            raise LocalModelSnapshotUnavailable("No inference endpoint is configured.")
        return self._root_url, self._chat_endpoint, self.api_key, False

    def _sync_managed_identity(self, *, response_model_id: Any = None, call_id: int | None = None) -> None:
        if self._server_manager is None:
            return
        runtime = self._server_manager.runtime_identity()
        contract = model_identity_contract(
            model_id=self.model_id,
            model_revision=self.model_revision,
            backend="llama_server_local",
            model_config_path=self._model_config_path,
            request_model_id=self.request_model_id,
            endpoint=self._chat_endpoint,
            receipt_path=None,
            identity_required=False,
        )
        contract["status"] = "verified_managed_sidecar" if runtime.get("status") == "ready" else "unverified"
        contract["verification_errors"] = [] if runtime.get("status") == "ready" else ["managed llama-server is not ready"]
        contract["runtime"] = runtime
        contract["parametric_adaptation"] = runtime.get("parametric_adaptation") or {
            "mode": "base_only",
            "adapter_path": None,
        }
        if response_model_id is not None:
            contract = bind_response_identity(contract, response_model_id)
        if call_id is not None:
            contract["generation_stats_call_id"] = call_id
        self.model_identity = contract

    def _refresh_props(self, *, root_url: str, api_key: str | None) -> None:
        """Query llama-server ``GET /props`` for ``n_ctx`` and ``modalities.vision``."""

        try:
            resp = self._client.get(
                f"{root_url}/props",
                headers=self._headers(api_key),
                timeout=10.0,
            )
            if resp.status_code != 200:
                return
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return
        if not isinstance(payload, dict):
            return

        defaults = payload.get("default_generation_settings")
        if isinstance(defaults, dict):
            n_ctx = defaults.get("n_ctx")
            if type(n_ctx) is int and n_ctx > 0:
                self._context_window_tokens = n_ctx

        modalities = payload.get("modalities")
        if isinstance(modalities, dict):
            self._supports_vision = bool(modalities.get("vision", False))
        self._props_loaded = True

    def warmup(self) -> None:
        """Ensure server is running, healthy (when supported), and ``/props`` is cached."""

        root_url, _, api_key, is_managed = self._ensure_connection()
        if is_managed:
            resp = self._client.get(
                f"{root_url}/health",
                headers=self._headers(api_key),
                timeout=10.0,
            )
            resp.raise_for_status()
        else:
            # Best-effort health check on external endpoints (Ollama/LM Studio may not expose /health).
            try:
                self._client.get(f"{root_url}/health", headers=self._headers(api_key), timeout=5.0)
            except httpx.HTTPError:
                pass
        self._refresh_props(root_url=root_url, api_key=api_key)

    def count_prompt_tokens(self, messages: list[dict[str, Any]]) -> int | None:
        """Return exact prompt tokens via llama-server ``/apply-template`` + ``/tokenize``."""

        root_url, _, api_key, _ = self._ensure_connection()
        if not self._props_loaded:
            self._refresh_props(root_url=root_url, api_key=api_key)

        headers = self._headers(api_key)
        template_payload: dict[str, Any] = {"messages": messages}
        if self.suppress_thinking:
            template_payload["chat_template_kwargs"] = {"enable_thinking": False}

        try:
            tmpl_resp = self._client.post(
                f"{root_url}/apply-template",
                headers=headers,
                json=template_payload,
                timeout=30.0,
            )
            if tmpl_resp.status_code != 200:
                return None
            tmpl_body = tmpl_resp.json()
            prompt_text = tmpl_body.get("prompt") if isinstance(tmpl_body, dict) else None
            if not isinstance(prompt_text, str):
                return None

            tok_resp = self._client.post(
                f"{root_url}/tokenize",
                headers=headers,
                json={
                    "content": prompt_text,
                    "add_special": True,
                    "parse_special": True,
                },
                timeout=30.0,
            )
            if tok_resp.status_code != 200:
                return None
            tok_body = tok_resp.json()
            tokens = tok_body.get("tokens") if isinstance(tok_body, dict) else None
            if isinstance(tokens, list):
                return int(len(tokens))
            return None
        except (httpx.HTTPError, ValueError, TypeError):
            return None

    def _build_seed_application(self, *, backend_name: str) -> dict[str, Any]:
        return {
            "schema_version": "open_agronomy_agent.llama_server_seed_application.v1",
            "requested_seed": self.seed,
            "applied_seed": self.seed if self.seed is not None else None,
            "status": "applied" if self.seed is not None else "not_configured",
            "backend": backend_name,
            "sampler": {
                "temperature": self.temperature,
                "top_p": self.top_p,
                "top_k": self.top_k,
                "sampling_mode": "argmax" if self.temperature == 0.0 else "stochastic",
            },
        }

    def _next_call_id(self) -> int:
        with self._call_id_lock:
            self.generation_stats_call_id += 1
            return self.generation_stats_call_id

    def generate(
        self,
        messages: list[dict[str, Any]],
        *,
        on_token: Callable[[dict[str, Any]], None] | None = None,
    ) -> str:
        """Generate a completion, streaming SSE tokens and populating full stats."""

        # Reset terminal stats so a failed call never exposes preceding call data.
        self.last_generation_stats = {"finish_reason": None}
        request_started_at = perf_counter()

        root_url, chat_endpoint, api_key, is_managed = self._ensure_connection()
        if not self._props_loaded:
            self._refresh_props(root_url=root_url, api_key=api_key)

        if (
            not is_managed
            and self.model_identity.get("identity_required")
            and self.model_identity.get("status") != "verified_runtime_receipt"
        ):
            errors = "; ".join(str(value) for value in self.model_identity.get("verification_errors") or [])
            raise RuntimeError(f"host model identity is not verified: {errors or 'unknown identity error'}")

        backend_name = "llama_server_local" if is_managed else "openai_compatible_http"
        seed_application = self._build_seed_application(backend_name=backend_name)

        payload: dict[str, Any] = {
            "model": self.request_model_id,
            "messages": messages,
            "max_tokens": int(self.max_tokens),
            "temperature": self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
            "stream": self.use_stream_generate,
            "cache_prompt": bool(self.prompt_cache_enabled),
        }
        if self.seed is not None:
            payload["seed"] = self.seed
        if self.use_stream_generate:
            payload["stream_options"] = {"include_usage": True}
        if self.suppress_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        headers = self._headers(api_key)
        turn_guard = (
            self._server_manager.acquire_turn()
            if (self._server_manager is not None and is_managed)
            else nullcontext()
        )

        with turn_guard:
            if self.use_stream_generate:
                content, meta = self._stream_chat_completion(
                    chat_endpoint=chat_endpoint,
                    headers=headers,
                    payload=payload,
                    request_started_at=request_started_at,
                    on_token=on_token,
                )
            else:
                content, meta = self._non_stream_chat_completion(
                    chat_endpoint=chat_endpoint,
                    headers=headers,
                    payload=payload,
                    request_started_at=request_started_at,
                )

        call_id = self._next_call_id()
        response_model_id = meta.get("response_model_id")
        if is_managed:
            self._sync_managed_identity(response_model_id=response_model_id, call_id=call_id)
        else:
            bound = bind_response_identity(self.model_identity, response_model_id)
            bound["generation_stats_call_id"] = call_id
            self.model_identity = bound

        stats = self._assemble_generation_stats(
            call_id=call_id,
            backend_name=backend_name,
            chat_endpoint=chat_endpoint,
            seed_application=seed_application,
            meta=meta,
        )
        self.last_generation_stats = stats
        return content.strip()

    def _stream_chat_completion(
        self,
        *,
        chat_endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        request_started_at: float,
        on_token: Callable[[dict[str, Any]], None] | None,
    ) -> tuple[str, dict[str, Any]]:
        chunks: list[str] = []
        finish_reason: str | None = None
        response_model_id: Any = None
        usage: dict[str, Any] = {}
        timings: dict[str, Any] = {}
        streamed_chunks = 0
        first_token_at: float | None = None
        stream_started = perf_counter()

        try:
            with self._client.stream(
                "POST",
                chat_endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            ) as response:
                response.raise_for_status()
                for raw_line in response.iter_lines():
                    if not raw_line:
                        continue
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        event = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("model") is not None:
                        response_model_id = event.get("model")
                    if isinstance(event.get("usage"), dict):
                        usage = dict(event["usage"])
                    if isinstance(event.get("timings"), dict):
                        timings = dict(event["timings"])

                    choices = event.get("choices")
                    if not isinstance(choices, list) or not choices:
                        # Guard against final usage/timings-only chunks with choices: []
                        continue
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        continue
                    if choice.get("finish_reason") is not None:
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    delta_text = delta.get("content")
                    if isinstance(delta_text, str) and delta_text:
                        now = perf_counter()
                        if first_token_at is None:
                            first_token_at = now
                        chunks.append(delta_text)
                        streamed_chunks += 1
                        decode_elapsed = max(0.0, now - first_token_at)
                        running_tps = (
                            round(streamed_chunks / decode_elapsed, 4)
                            if decode_elapsed > 0.0 and streamed_chunks > 1
                            else None
                        )
                        if on_token is not None:
                            try:
                                on_token(
                                    {
                                        "text": delta_text,
                                        "generation_tokens": streamed_chunks,
                                        "generation_tps": running_tps,
                                    }
                                )
                            except Exception:
                                pass
        except httpx.HTTPError as exc:
            raise RuntimeError(f"host model service unavailable at {chat_endpoint}: {exc}") from exc

        stream_ended = perf_counter()
        content = "".join(chunks)
        if not content.strip():
            raise RuntimeError("host model service returned an empty chat completion")

        return content, {
            "streamed": True,
            "finish_reason": finish_reason,
            "response_model_id": response_model_id,
            "usage": usage,
            "timings": timings,
            "streamed_chunks": streamed_chunks,
            "request_started_at": request_started_at,
            "stream_started": stream_started,
            "first_token_at": first_token_at,
            "stream_ended": stream_ended,
        }

    def _non_stream_chat_completion(
        self,
        *,
        chat_endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        request_started_at: float,
    ) -> tuple[str, dict[str, Any]]:
        stream_started = perf_counter()
        try:
            response = self._client.post(
                chat_endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"host model service unavailable at {chat_endpoint}: {exc}") from exc
        stream_ended = perf_counter()

        try:
            choice = body["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("host model service returned an invalid chat completion payload") from exc
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("host model service returned an empty chat completion")

        usage = body.get("usage") if isinstance(body, dict) and isinstance(body.get("usage"), dict) else {}
        timings = body.get("timings") if isinstance(body, dict) and isinstance(body.get("timings"), dict) else {}
        return content, {
            "streamed": False,
            "finish_reason": choice.get("finish_reason"),
            "response_model_id": body.get("model") if isinstance(body, dict) else None,
            "usage": dict(usage),
            "timings": dict(timings),
            "streamed_chunks": 0,
            "request_started_at": request_started_at,
            "stream_started": stream_started,
            "first_token_at": None,
            "stream_ended": stream_ended,
        }

    def _assemble_generation_stats(
        self,
        *,
        call_id: int,
        backend_name: str,
        chat_endpoint: str,
        seed_application: dict[str, Any],
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        usage: dict[str, Any] = meta["usage"]
        timings: dict[str, Any] = meta["timings"]
        prompt_details = usage.get("prompt_tokens_details")
        prompt_details = prompt_details if isinstance(prompt_details, dict) else {}

        # Extract token counts preferring llama-server native timings / usage.
        cache_n_raw = timings.get("cache_n")
        if cache_n_raw is None:
            cache_n_raw = prompt_details.get("cached_tokens")
        cached_prompt_tokens = int(cache_n_raw) if isinstance(cache_n_raw, (int, float)) else 0

        prompt_n_raw = timings.get("prompt_n")
        usage_prompt_tokens = usage.get("prompt_tokens")
        if isinstance(usage_prompt_tokens, int):
            prompt_tokens: int | None = usage_prompt_tokens
        elif isinstance(prompt_n_raw, (int, float)):
            prompt_tokens = int(prompt_n_raw) + cached_prompt_tokens
        else:
            prompt_tokens = None

        if isinstance(prompt_n_raw, (int, float)):
            uncached_prompt_tokens: int | None = int(prompt_n_raw)
        elif prompt_tokens is not None:
            uncached_prompt_tokens = max(0, prompt_tokens - cached_prompt_tokens)
        else:
            uncached_prompt_tokens = None

        predicted_n_raw = timings.get("predicted_n")
        usage_completion_tokens = usage.get("completion_tokens")
        if isinstance(usage_completion_tokens, int):
            generation_tokens = usage_completion_tokens
        elif isinstance(predicted_n_raw, (int, float)):
            generation_tokens = int(predicted_n_raw)
        else:
            generation_tokens = int(meta["streamed_chunks"])

        total_tokens = usage.get("total_tokens")
        if total_tokens is None and prompt_tokens is not None:
            total_tokens = prompt_tokens + generation_tokens

        request_started_at: float = meta["request_started_at"]
        stream_started: float = meta["stream_started"]
        first_token_at: float | None = meta["first_token_at"]
        stream_ended: float = meta["stream_ended"]

        generation_elapsed_ms = round((stream_ended - stream_started) * 1000.0, 3)
        ttft_ms = (
            round((first_token_at - request_started_at) * 1000.0, 3)
            if first_token_at is not None
            else None
        )
        stream_ttft_ms = (
            round((first_token_at - stream_started) * 1000.0, 3)
            if first_token_at is not None
            else None
        )

        # Prefer llama-server's native decode timing when present, else wall-clock decode.
        predicted_ms_raw = timings.get("predicted_ms")
        if isinstance(predicted_ms_raw, (int, float)) and predicted_ms_raw >= 0:
            decode_ms: float | None = round(float(predicted_ms_raw), 3)
        elif first_token_at is not None and generation_tokens > 1:
            decode_ms = round((stream_ended - first_token_at) * 1000.0, 3)
        else:
            decode_ms = None

        prompt_tps: float | None = None
        prompt_tps_basis: str | None = None
        if isinstance(timings.get("prompt_per_second"), (int, float)):
            prompt_tps = round(float(timings["prompt_per_second"]), 4)
            prompt_tps_basis = "llama_server_timings"
        elif (
            isinstance(timings.get("prompt_ms"), (int, float))
            and float(timings["prompt_ms"]) > 0
            and uncached_prompt_tokens is not None
            and uncached_prompt_tokens > 0
        ):
            prompt_tps = round(uncached_prompt_tokens / (float(timings["prompt_ms"]) / 1000.0), 4)
            prompt_tps_basis = "llama_server_timings"

        generation_tps: float | None = None
        generation_tps_basis: str | None = None
        if isinstance(timings.get("predicted_per_second"), (int, float)):
            generation_tps = round(float(timings["predicted_per_second"]), 4)
            generation_tps_basis = "llama_server_timings"
        elif decode_ms is not None and decode_ms > 0 and generation_tokens > 0:
            generation_tps = round(generation_tokens / (decode_ms / 1000.0), 4)
            generation_tps_basis = "wall_clock_decode"

        prompt_cache_hit = cached_prompt_tokens > 0
        if not self.prompt_cache_enabled:
            prompt_cache_status = "disabled"
        elif prompt_cache_hit:
            prompt_cache_status = "reused_saved_prefix"
        else:
            prompt_cache_status = "miss"

        return {
            "generation_stats_call_id": call_id,
            "backend": backend_name,
            "streamed": bool(meta["streamed"]),
            "endpoint": chat_endpoint,
            "request_model_id": self.request_model_id,
            "response_model_id": meta.get("response_model_id"),
            "finish_reason": meta.get("finish_reason"),
            "prompt_tokens": prompt_tokens,
            "generation_tokens": generation_tokens,
            "cached_prompt_tokens": cached_prompt_tokens,
            "uncached_prompt_tokens": uncached_prompt_tokens,
            "total_tokens": total_tokens,
            "prompt_tps": prompt_tps,
            "generation_tps": generation_tps,
            "prompt_tps_basis": prompt_tps_basis,
            "generation_tps_basis": generation_tps_basis,
            "time_to_first_token_ms": ttft_ms,
            "stream_time_to_first_token_ms": stream_ttft_ms,
            "decode_ms": decode_ms,
            "generation_elapsed_ms": generation_elapsed_ms,
            "elapsed_ms": generation_elapsed_ms,
            "prompt_cache_enabled": self.prompt_cache_enabled,
            "prompt_cache_hit": prompt_cache_hit,
            "prompt_cache_status": prompt_cache_status,
            "cache_scope": self._cache_scope,
            "seed_application": seed_application,
            "generation_lock_model_id": self.model_id,
            "generation_lock_model_revision": self.model_revision,
            "timings": deepcopy(timings) if timings else None,
            "model_identity": deepcopy(self.model_identity),
        }
