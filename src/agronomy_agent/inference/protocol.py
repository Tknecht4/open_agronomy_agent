"""Shared backend protocol and typed model/runtime specifications for inference."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class LLMBackend(Protocol):
    """Runtime contract shared by managed llama-server and external OpenAI backends."""

    max_tokens: int
    model_identity: dict[str, Any]
    last_generation_stats: dict[str, Any]
    generation_stats_call_id: int

    @property
    def context_window_tokens(self) -> int | None:
        """Return the active model context window when known from the server."""

    @property
    def supports_vision(self) -> bool:
        """Return True when the active model/server advertises vision support."""

    def generate(
        self,
        messages: list[dict[str, Any]],
        *,
        on_token: Callable[[dict[str, Any]], None] | None = None,
    ) -> str:
        """Generate a completion for chat messages, optionally streaming tokens."""

    def count_prompt_tokens(self, messages: list[dict[str, Any]]) -> int | None:
        """Return exact prompt token count from the backend tokenizer, or None."""

    def warmup(self) -> None:
        """Ensure the inference server is running, healthy, and inspected."""

    def set_cache_scope(self, scope: str) -> None:
        """Validate and record the logical cache scope for subsequent requests."""


@dataclass(frozen=True)
class MmprojSpec:
    """Optional multimodal projector GGUF pinned alongside a catalog model."""

    filename: str
    bytes: int
    sha256: str
    optional: bool = True


@dataclass(frozen=True)
class MtpDraftSpec:
    """Optional Multi-Token Prediction (MTP) drafter GGUF pinned alongside a catalog model."""

    filename: str
    bytes: int
    sha256: str
    draft_n_max: int = 3
    optional: bool = True


@dataclass(frozen=True)
class CatalogModelSpec:
    """Pinned GGUF model entry from ``configs/model_catalog.json``."""

    model_id: str
    label: str
    family: str
    role: str
    quality_gate: str
    license: str
    gated: bool
    repo_id: str
    revision: str
    quantization: str
    filename: str
    bytes: int
    sha256: str
    mmproj: MmprojSpec | None = None
    mtp_draft: MtpDraftSpec | None = None
    recommended_min_ram_gb: int = 8
    context_size: int = 8192
    kv_cache_type: str = "f16"
    flash_attention: bool = True
    reasoning_budget: int = 0
    reasoning_format: str = "deepseek"
    default_max_tokens: int = 640
    temperature: float = 0.0
    top_p: float = 0.9
    top_k: int = 0
    seed: int | None = 42


@dataclass(frozen=True)
class DropInModelSpec:
    """User-supplied local GGUF discovered under ``<app_data_dir>/models/*.gguf``."""

    model_id: str
    label: str
    path: Path
    bytes: int
    sha256: str | None = None


@dataclass(frozen=True)
class LlamaServerModelSpec:
    """Concrete local GGUF launch target passed to ``LlamaServerManager``."""

    model_id: str
    gguf_path: Path
    expected_sha256: str | None = None
    expected_bytes: int | None = None
    model_revision: str | None = None
    family: str | None = None
    mmproj_path: Path | None = None
    mmproj_expected_sha256: str | None = None
    mmproj_expected_bytes: int | None = None
    mtp_draft_path: Path | None = None
    mtp_draft_expected_sha256: str | None = None
    mtp_draft_expected_bytes: int | None = None
    mtp_draft_n_max: int = 3
    context_size: int = 8192
    kv_cache_type: str = "f16"
    flash_attention: bool = True
    reasoning_budget: int = 0
    reasoning_format: str = "deepseek"
