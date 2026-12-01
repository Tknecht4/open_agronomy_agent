"""Shared application context, runtime controls, and verified corpus-audit caching."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from fastapi import HTTPException, Request

from agronomy_agent.corpus_governance import (
    audit_runtime_corpora,
    runtime_corpus_bundle_sha256,
    runtime_corpus_stat_fingerprint,
)
from agronomy_agent.inference import LlamaServerManager, discover_drop_in_ggufs
from agronomy_agent.model_assets import pinned_model_assets
from agronomy_agent.paths import repo_path
from agronomy_agent.server import auth as server_auth
from agronomy_agent.server.services.attachment_scanner import LocalAttachmentScanner
from agronomy_agent.server.services.geospatial_service import refresh_local_layers
from agronomy_agent.server.services.model_installation import ModelInstallation
from agronomy_agent.server.services.spatial_pack_manager import SpatialPackManager
from agronomy_agent.server.settings import ServerSettings, make_corpus_audit_id
from agronomy_agent.server.storage.db import TraceStore
from agronomy_agent.knowledge_updates import read_activation, validate_activation_freshness

_ANSWER_TIME_COVERAGE_LIST_FIELDS = (
    "registered_source_ids",
    "distributable_source_ids",
    "retrieved_source_ids",
    "retrieved_context_source_ids",
)
_SESSION_OWNER_CONTEXT_KEY = "_session_owner_user_id"

# In-process verified corpus audit cache keyed by (root, rag_config, stat_fingerprint).
_CORPUS_AUDIT_CACHE_LOCK = Lock()
_CORPUS_AUDIT_CACHE: dict[tuple[Any, ...], tuple[str, str, int, str | None]] = {}


def hash_payload(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def answer_time_knowledge_coverage(trace: Any) -> dict[str, Any]:
    """Return a minimized snapshot of the Canadian coverage state stored with a turn."""
    metadata = trace.get("metadata") if isinstance(trace, dict) and isinstance(trace.get("metadata"), dict) else {}
    agno_runtime = metadata.get("agno_runtime") if isinstance(metadata.get("agno_runtime"), dict) else {}
    if "canadian_coverage_boundaries" in metadata:
        raw_boundaries = metadata.get("canadian_coverage_boundaries")
        record_source = "trace_metadata"
    elif "canadian_coverage_boundaries" in agno_runtime:
        raw_boundaries = agno_runtime.get("canadian_coverage_boundaries")
        record_source = "legacy_agno_runtime_metadata"
    else:
        return {
            "schema_version": "open_agronomy_agent.answer_time_knowledge_coverage.v1",
            "capture_status": "not_captured",
            "record_source": None,
            "boundaries": [],
        }

    if not isinstance(raw_boundaries, list):
        return {
            "schema_version": "open_agronomy_agent.answer_time_knowledge_coverage.v1",
            "capture_status": "invalid_snapshot",
            "record_source": record_source,
            "boundaries": [],
        }

    boundaries: list[dict[str, Any]] = []
    for raw_boundary in raw_boundaries[:20]:
        if not isinstance(raw_boundary, dict):
            continue
        jurisdiction = str(raw_boundary.get("jurisdiction") or "").strip()[:120]
        status = str(raw_boundary.get("status") or "").strip()[:120]
        if not jurisdiction or not status:
            continue
        boundary: dict[str, Any] = {
            "jurisdiction": jurisdiction,
            "status": status,
            "requires_prompt_boundary": (
                raw_boundary.get("requires_prompt_boundary")
                if isinstance(raw_boundary.get("requires_prompt_boundary"), bool)
                else None
            ),
        }
        for field_name in _ANSWER_TIME_COVERAGE_LIST_FIELDS:
            values = raw_boundary.get(field_name)
            boundary[field_name] = (
                list(dict.fromkeys(str(value).strip()[:240] for value in values if str(value).strip()))[:100]
                if isinstance(values, list)
                else []
            )
        boundaries.append(boundary)

    return {
        "schema_version": "open_agronomy_agent.answer_time_knowledge_coverage.v1",
        "capture_status": (
            "captured"
            if boundaries
            else ("captured_no_boundary" if not raw_boundaries else "invalid_snapshot")
        ),
        "record_source": record_source,
        "boundaries": boundaries,
    }


def run_corpus_audit(settings: ServerSettings, store: Any) -> str:
    """Verify runtime corpora with in-process stat cache + SQLite content-hash receipt."""
    root = repo_path(".").resolve()
    config_path = repo_path(settings.default_rag_config).resolve()

    cache_key: tuple[str, tuple[Any, ...]] | None = None
    try:
        stat_key = runtime_corpus_stat_fingerprint(root=root, rag_config_path=config_path)
        cache_key = (settings.default_rag_config, stat_key)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _CORPUS_AUDIT_CACHE_LOCK:
            cached = _CORPUS_AUDIT_CACHE.get(cache_key)
        if cached is not None:
            audit_id, corpus_hash, corpus_count, bundle_sha = cached
            store.create_corpus_audit(
                audit_id,
                settings.default_rag_config,
                corpus_hash,
                corpus_count,
                verified_bundle_sha256=bundle_sha,
            )
            return audit_id

    bundle_sha = runtime_corpus_bundle_sha256(root=root, rag_config_path=config_path)
    if bundle_sha is not None and hasattr(store, "get_verified_corpus_audit"):
        persisted = store.get_verified_corpus_audit(settings.default_rag_config, bundle_sha)
        if persisted is not None:
            audit_id = str(persisted["id"])
            corpus_hash = str(persisted["corpus_hash"])
            corpus_count = int(persisted["corpus_count"])
            if cache_key is not None:
                with _CORPUS_AUDIT_CACHE_LOCK:
                    _CORPUS_AUDIT_CACHE[cache_key] = (audit_id, corpus_hash, corpus_count, bundle_sha)
            return audit_id

    report = audit_runtime_corpora(root=root, rag_config_path=config_path)
    if report.get("status") != "pass":
        errors = report.get("errors") or ["unknown runtime corpus audit failure"]
        raise RuntimeError("active RAG corpus audit failed: " + "; ".join(str(value) for value in errors))
    identity = {
        "rag_config": settings.default_rag_config,
        "rag_config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
        "policy_manifest": report.get("policy_manifest"),
        "corpora": [
            {
                "path": row.get("path"),
                "sha256": row.get("sha256"),
                "rows": row.get("rows"),
                "runtime_eligibility": row.get("runtime_eligibility"),
            }
            for row in report.get("corpora") or []
        ],
    }
    serialized = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    corpus_hash = hashlib.sha256(serialized).hexdigest()
    corpus_count = sum(int(row.get("rows") or 0) for row in report.get("corpora") or [])
    audit_id = make_corpus_audit_id([settings.default_rag_config, corpus_hash])
    store.create_corpus_audit(
        audit_id,
        settings.default_rag_config,
        corpus_hash,
        corpus_count,
        verified_bundle_sha256=bundle_sha,
    )
    if cache_key is not None:
        with _CORPUS_AUDIT_CACHE_LOCK:
            _CORPUS_AUDIT_CACHE[cache_key] = (audit_id, corpus_hash, corpus_count, bundle_sha)
    return audit_id


@dataclass
class AppContext:
    settings: ServerSettings
    store: TraceStore
    runtime_model_config: dict[str, Any]
    serving_model_id: str
    assistant_model_id: str
    serving_revision: str | None
    assistant_revision: str | None
    answer_model_revisions: dict[str, str | None]
    operator_model_ids: set[str]
    selectable_runtime_rag_configs: tuple[str, ...]
    model_installation: ModelInstallation
    model_installation_local: bool
    job_execution: dict[str, Any]
    ephemeral_private_scanner: LocalAttachmentScanner = field(default_factory=LocalAttachmentScanner)
    local_pairing_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    spatial_pack_manager: SpatialPackManager | None = None
    llama_server_manager: LlamaServerManager | None = None

    def __post_init__(self) -> None:
        app_data_dir = self.settings.resolved_app_data_dir
        if self.spatial_pack_manager is None:
            self.spatial_pack_manager = SpatialPackManager(app_data_dir=app_data_dir)
        if self.llama_server_manager is None:
            self.llama_server_manager = LlamaServerManager(app_data_dir=app_data_dir)
        refresh_local_layers(app_data_dir=app_data_dir)

    def get_spatial_pack_manager(self) -> SpatialPackManager:
        if self.spatial_pack_manager is None:
            self.spatial_pack_manager = SpatialPackManager(app_data_dir=self.settings.resolved_app_data_dir)
        return self.spatial_pack_manager

    def resolve_user(self, request: Request) -> dict[str, Any]:
        return server_auth.resolve_local_user(self.store, self.settings, request)

    def local_workspace(self, user: dict[str, Any]) -> dict[str, Any]:
        return server_auth.local_workspace_for_user(self.store, user)

    def require_workspace(self, user: dict[str, Any], workspace_id: str) -> dict[str, Any]:
        return server_auth.require_workspace_for_user(self.store, user, workspace_id)

    def require_workspace_write(self, user: dict[str, Any], workspace_id: str) -> dict[str, Any]:
        return server_auth.require_workspace_role(
            self.store, user, workspace_id, server_auth.WORKSPACE_WRITE_ROLES
        )

    def require_local_dev_feature(self, request: Request) -> dict[str, Any]:
        if not self.settings.allow_local_dev_auth:
            raise HTTPException(status_code=404, detail="local cockpit endpoint not available")
        return self.resolve_user(request)

    def authorize_farm_workspace(
        self,
        request: Request,
        write: bool,
        workspace_id: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        user = self.resolve_user(request)
        resolved_workspace_id = workspace_id or self.local_workspace(user)["id"]
        workspace = (
            self.require_workspace_write(user, resolved_workspace_id)
            if write
            else self.require_workspace(user, resolved_workspace_id)
        )
        return workspace, user

    def authorize_field(
        self,
        request: Request,
        field_id: str,
        write: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        user = self.resolve_user(request)
        record = self.store.get_phase4_field_context(field_id)
        metadata = record.get("metadata") if isinstance(record, dict) and isinstance(record.get("metadata"), dict) else {}
        open_meta = metadata.get("open_agronomy_agent") if isinstance(metadata.get("open_agronomy_agent"), dict) else {}
        if not record or open_meta.get("kind") != "map_field":
            raise HTTPException(status_code=404, detail="field not found")
        if write:
            self.require_workspace_write(user, record["workspace_id"])
        else:
            self.require_workspace(user, record["workspace_id"])
        return record, user

    def session_owner_id(self, session: dict[str, Any]) -> str | None:
        context = session.get("context") if isinstance(session.get("context"), dict) else {}
        extra = context.get("extra") if isinstance(context.get("extra"), dict) else {}
        owner_id = str(extra.get(_SESSION_OWNER_CONTEXT_KEY) or "").strip()
        return owner_id or None

    def context_with_session_owner(self, context: dict[str, Any] | None, user_id: str) -> dict[str, Any]:
        owned = dict(context or {})
        extra = dict(owned.get("extra") or {}) if isinstance(owned.get("extra"), dict) else {}
        extra[_SESSION_OWNER_CONTEXT_KEY] = str(user_id)
        owned["extra"] = extra
        return owned

    def uses_anonymous_local_profile(self, request: Request) -> bool:
        return bool(
            self.settings.allow_local_dev_auth
            and not request.cookies.get("agronomy_session")
            and not request.headers.get("Authorization")
            and not request.headers.get("X-Agronomy-User-Email")
        )

    def session_visible_to_user(
        self,
        session: dict[str, Any],
        *,
        request: Request,
        user: dict[str, Any],
    ) -> bool:
        owner_id = self.session_owner_id(session)
        if owner_id:
            return owner_id == str(user["id"])
        return self.uses_anonymous_local_profile(request)

    def session_response(self, session: dict[str, Any]) -> dict[str, Any]:
        response = dict(session)
        context = dict(response.get("context") or {}) if isinstance(response.get("context"), dict) else {}
        extra = dict(context.get("extra") or {}) if isinstance(context.get("extra"), dict) else {}
        extra.pop(_SESSION_OWNER_CONTEXT_KEY, None)
        context["extra"] = extra
        response["context"] = context
        response["turns"] = [
            {
                **turn,
                "knowledge_coverage": answer_time_knowledge_coverage(turn.get("trace")),
            }
            for turn in response.get("turns", [])
            if isinstance(turn, dict)
        ]
        return response

    def require_owned_session(
        self,
        request: Request,
        session_id: str,
        *,
        user: dict[str, Any] | None = None,
        include_turns: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        resolved_user = user or self.resolve_user(request)
        session = self.store.get_session(session_id, include_turns=include_turns)
        if not session or not self.session_visible_to_user(session, request=request, user=resolved_user):
            raise HTTPException(status_code=404, detail="session not found")
        return session, resolved_user

    def runtime_rag_config(self, requested: str | None) -> str:
        if self.settings.knowledge_update_root is not None:
            activation = read_activation(self.settings.knowledge_update_root)
            if activation is not None:
                try:
                    validate_activation_freshness(activation)
                    if self.settings.knowledge_update_trust_policy is not None:
                        self.settings.knowledge_update_trust_policy.validate_freshness()
                except ValueError as exc:
                    raise HTTPException(
                        status_code=503,
                        detail=(
                            "The active knowledge release or its signer trust policy has expired; "
                            "install a current signed release and reviewed trust policy."
                        ),
                    ) from exc
        selected = str(requested or self.settings.default_rag_config)
        if self.settings.allow_rag_config_override:
            if selected in self.selectable_runtime_rag_configs:
                return selected
            raise HTTPException(
                status_code=409,
                detail=(
                    "RAG configuration is not in the active runtime-profile registry. "
                    "Register and hash-bind the profile before selecting it."
                ),
            )
        if repo_path(selected).resolve() != repo_path(self.settings.default_rag_config).resolve():
            raise HTTPException(
                status_code=409,
                detail=(
                    "RAG configuration is operator-managed. Activate a reviewed signed knowledge release "
                    "instead of selecting a client-supplied configuration."
                ),
            )
        return self.settings.default_rag_config

    def runtime_model_id(self, requested: str | None, *, mode: str | None) -> str:
        selected = str(requested or self.settings.default_model_id)
        if mode == "mock" and selected == "mock":
            return selected
        if self.settings.allow_model_id_override or selected in self.operator_model_ids:
            return selected
        if self.settings.allow_local_dev_auth and selected.startswith("local:"):
            drop_ins = {
                spec.model_id
                for spec in discover_drop_in_ggufs(app_data_dir=self.settings.resolved_app_data_dir)
            }
            if selected in drop_ins:
                return selected
        raise HTTPException(
            status_code=409,
            detail=(
                "Model selection is operator-managed. Promote a reviewed model profile "
                "instead of selecting a client-supplied model."
            ),
        )

    def runtime_mode(self, mode: str) -> str:
        if mode == "mock" and not self.settings.allow_model_id_override:
            raise HTTPException(
                status_code=409,
                detail="Mock mode is development-only and is disabled on the operator-managed runtime.",
            )
        return mode

    def installation_profile(self, model_id: str, revision: str | None) -> dict[str, Any]:
        if not self.model_installation_local:
            return {}
        assets = pinned_model_assets(model_id, revision)
        if not assets:
            return {}
        phase, detail = self.model_installation.status(model_id)
        return {
            "download_bytes": sum(asset.size for asset in assets),
            "download_allowed": self.settings.network_mode == "online",
            "install_status": phase,
            "install_detail": detail,
        }
