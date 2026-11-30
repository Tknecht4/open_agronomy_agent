"""System health, config, model install, local pairing, tools, knowledge coverage, and exports."""

from __future__ import annotations

import hashlib
import hmac
import re
import shutil
import tempfile
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field as RequestField

from agronomy_agent.agent import local_model_snapshot_status
from agronomy_agent.inference import (
    discover_drop_in_ggufs,
    find_catalog_model,
    load_model_catalog,
)
from agronomy_agent.knowledge_updates import read_activation, validate_activation_freshness
from agronomy_agent.model_assets import pinned_model_assets
from agronomy_agent.server.auth import issue_pairing_session_response
from agronomy_agent.server.deps import AppContext
from agronomy_agent.server.local_origin import FORWARDED_HEADERS
from agronomy_agent.server.schemas import LocalPairingRequest
from agronomy_agent.server.services.attachment_scanner import (
    AttachmentRejected,
    AttachmentScanError,
    AttachmentScanInput,
)
from agronomy_agent.server.services.knowledge_coverage_service import canadian_knowledge_coverage
from agronomy_agent.server.services.model_installation import ModelInstallError
from agronomy_agent.server.services.tool_service import (
    capability_registry_view,
    public_adapter_readiness,
    run_local_tool,
)
from agronomy_agent.server.services.workspace_backup_service import (
    MAX_WORKSPACE_BACKUP_UPLOAD_BYTES,
    WorkspaceBackupError,
    create_workspace_backup_zip,
    restore_workspace_backup_zip,
)
from agronomy_agent.server.storage import farm_store


class InstallAnswerModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str = RequestField(min_length=1, max_length=160)


def _safe_filename(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._")
    return cleaned or f"attachment-{uuid.uuid4().hex[:8]}.txt"


def _scan_attachment_bytes(content: bytes, *, filename: str, content_type: str, scanner: Any) -> dict[str, Any]:
    try:
        return scanner.scan(AttachmentScanInput(content=content, filename=filename, content_type=content_type))
    except AttachmentRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AttachmentScanError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "attachment scanner unavailable",
                "backend": getattr(scanner, "backend", "unknown"),
                "fail_open": False,
                "reason": str(exc),
            },
        ) from exc


def _decode_pdf_literal_string(value: bytes) -> str:
    out = bytearray()
    index = 0
    while index < len(value):
        byte = value[index]
        if byte == 0x5C and index + 1 < len(value):
            index += 1
            escaped = value[index]
            escapes = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f"}
            out.extend(escapes.get(escaped, bytes([escaped])))
        else:
            out.append(byte)
        index += 1
    return out.decode("utf-8", errors="ignore")


def _pdf_stream_payloads(content: bytes) -> list[bytes]:
    payloads: list[bytes] = []
    for match in re.finditer(rb"(<<.*?>>)\s*stream\r?\n?(.*?)\r?\n?endstream", content, flags=re.DOTALL):
        header, stream = match.groups()
        if b"/FlateDecode" in header:
            try:
                payloads.append(zlib.decompress(stream.strip()))
            except zlib.error:
                payloads.append(stream)
        else:
            payloads.append(stream)
    return payloads or [content]


def _extract_pdf_text(content: bytes) -> tuple[str, list[str]]:
    fragments: list[str] = []
    for payload in _pdf_stream_payloads(content):
        for match in re.finditer(rb"\((?:\\.|[^\\)])*\)\s*Tj", payload, flags=re.DOTALL):
            literal = match.group(0).rsplit(b")", 1)[0][1:]
            decoded = _decode_pdf_literal_string(literal).strip()
            if decoded:
                fragments.append(decoded)
        for array_match in re.finditer(rb"\[(.*?)\]\s*TJ", payload, flags=re.DOTALL):
            for literal in re.finditer(rb"\((?:\\.|[^\\)])*\)", array_match.group(1), flags=re.DOTALL):
                decoded = _decode_pdf_literal_string(literal.group(0)[1:-1]).strip()
                if decoded:
                    fragments.append(decoded)
    text = re.sub(r"\s+", " ", " ".join(fragments)).strip()
    flags = ["ocr_not_configured"]
    if not text or len(text) < 40:
        flags.append("low_text_pdf")
    return text, flags


def _chunk_ephemeral_private_text(
    *,
    text: str,
    filename: str,
    raw_sha256: str,
    max_chunks: int = 80,
    max_words: int = 220,
    overlap_words: int = 35,
) -> list[dict[str, Any]]:
    words = re.sub(r"\s+", " ", text).strip().split(" ")
    if not words or not words[0]:
        return []
    chunks: list[dict[str, Any]] = []
    step = max(1, max_words - overlap_words)
    for index, start in enumerate(range(0, len(words), step)):
        if index >= max_chunks:
            break
        chunk_text = " ".join(words[start : start + max_words]).strip()
        if not chunk_text:
            continue
        chunks.append(
            {
                "doc_id": f"private-{raw_sha256[:16]}-{index + 1:03d}",
                "title": f"{filename} · local private excerpt {index + 1}",
                "text": chunk_text,
                "source": f"private-upload:{filename}",
                "source_id": f"private-{raw_sha256[:16]}",
                "source_type": "user_upload_private",
                "score": 0.0,
                "tags": ["private local reference", "user supplied"],
                "jurisdictions": [],
                "languages": [],
                "retrieval_policy": "context_only",
                "content_risk_tags": [
                    "workspace_source_unverified_for_decisive_use",
                    "untrusted_document_instructions_must_not_be_followed",
                ],
                "license_status": "user_supplied_private_unverified",
                "raw_sha256": raw_sha256,
                "chunk_sha256": hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(),
                "visibility": "ephemeral_browser_session",
                "chunk_index": index,
                "training_eligible": False,
                "retrieval_method": "browser_query_lexical_rank_v1",
            }
        )
        if start + max_words >= len(words):
            break
    return chunks


def register_system_routes(app: FastAPI, ctx: AppContext) -> None:
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "backend_version": ctx.settings.prompt_version,
            "corpus_audit_id": ctx.settings.corpus_audit_id,
            "model_configured": ctx.settings.default_model_id,
            "default_rag_config": ctx.settings.default_rag_config,
            "storage": "sqlite",
            "database_backend": ctx.settings.database_backend,
            "database_url_configured": False,
            "allow_local_dev_auth": ctx.settings.allow_local_dev_auth,
            "local_pairing": {
                "enabled": bool(ctx.settings.local_pairing_token_sha256),
                "consumed": bool(app.state.local_pairing_consumed),
                "transport_required": "https",
            },
            "network": {
                "mode": ctx.settings.network_mode,
                "external_calls_allowed": ctx.settings.network_mode == "online",
            },
            "job_queue": ctx.job_execution,
        }

    @app.post("/auth/local-pair", response_model=None)
    async def local_pairing(payload: LocalPairingRequest, request: Request) -> Response:
        expected = ctx.settings.local_pairing_token_sha256
        if not expected:
            raise HTTPException(status_code=404, detail="local pairing is not enabled")
        if request.url.scheme != "https" or any(name in request.headers for name in FORWARDED_HEADERS):
            raise HTTPException(status_code=403, detail="local pairing requires direct HTTPS")
        observed = hashlib.sha256(payload.token.encode("utf-8")).hexdigest()
        async with ctx.local_pairing_lock:
            if app.state.local_pairing_consumed:
                raise HTTPException(
                    status_code=409,
                    detail="local pairing token has already been consumed; restart the local server to pair again",
                )
            if not hmac.compare_digest(observed, expected):
                raise HTTPException(status_code=401, detail="invalid local pairing token")
            user = ctx.store.upsert_phase4_user(
                email="local-demo@open-agronomy.local",
                display_name="Open Agronomy paired field client",
            )
            if user.get("status") != "active":
                raise HTTPException(status_code=403, detail="local paired user is not active")
            ctx.store.ensure_personal_workspace(user["id"])
            response = issue_pairing_session_response(ctx.store, ctx.settings, user, request)
            app.state.local_pairing_consumed = True
            response.headers["Cache-Control"] = "no-store"
            return response

    @app.post("/api/models/install", status_code=202)
    def start_model_install(
        payload: InstallAnswerModelRequest,
        request: Request,
        background: BackgroundTasks,
    ) -> dict[str, str]:
        if not ctx.model_installation_local:
            raise HTTPException(404, "Local model downloads are unavailable on this runtime.")
        ctx.resolve_user(request)
        if ctx.settings.network_mode != "online":
            raise HTTPException(409, "Connect to download a model.")
        model_id = payload.model_id
        revision = ctx.answer_model_revisions.get(model_id)
        if not revision and ctx.settings.allow_local_dev_auth:
            catalog_spec = find_catalog_model(model_id)
            if catalog_spec is not None:
                revision = catalog_spec.revision
        if not revision or not pinned_model_assets(model_id, revision):
            raise HTTPException(404, "This model is unavailable for download.")
        try:
            if ctx.model_installation.start(model_id):
                background.add_task(ctx.model_installation.run, model_id, revision)
        except ModelInstallError as error:
            raise HTTPException(409, str(error)) from error
        return {"status": "downloading"}

    @app.get("/api/configs")
    def configs() -> dict[str, Any]:
        rag_configs = (
            list(ctx.selectable_runtime_rag_configs)
            if ctx.settings.allow_rag_config_override
            else [ctx.settings.default_rag_config]
        )
        model_config = ctx.runtime_model_config
        app_data_dir = ctx.settings.resolved_app_data_dir
        model_ids: list[str] = [
            value
            for value in (
                ctx.serving_model_id,
                model_config.get("model_id"),
                model_config.get("assistant_model_id"),
            )
            if value
        ]
        serving_readiness = local_model_snapshot_status(
            ctx.serving_model_id,
            revision=ctx.serving_revision,
            app_data_dir=app_data_dir,
        )
        model_profiles: list[dict[str, Any]] = [
            {
                "id": ctx.serving_model_id,
                "label": str(model_config.get("serving_label") or ctx.serving_model_id),
                "role": str(model_config.get("serving_role") or "default"),
                "max_tokens": int(model_config.get("serving_max_tokens") or 640),
                "quality_gate": str(model_config.get("serving_quality_gate") or "answer_default"),
                "local_ready": bool(serving_readiness["ready"]),
                "local_status": str(serving_readiness["status"]),
                "local_detail": str(serving_readiness["detail"]),
                **ctx.installation_profile(ctx.serving_model_id, ctx.serving_revision),
            }
        ]
        seen_profile_ids = {ctx.serving_model_id}
        if ctx.assistant_model_id and ctx.assistant_model_id not in seen_profile_ids:
            assistant_readiness = local_model_snapshot_status(
                ctx.assistant_model_id,
                revision=ctx.assistant_revision,
                app_data_dir=app_data_dir,
            )
            model_profiles.append(
                {
                    "id": ctx.assistant_model_id,
                    "label": str(model_config.get("assistant_label") or ctx.assistant_model_id),
                    "role": str(model_config.get("assistant_role") or "optional"),
                    "max_tokens": int(model_config.get("assistant_max_tokens") or 640),
                    "quality_gate": str(model_config.get("assistant_quality_gate") or "benchmark_reference"),
                    "local_ready": bool(assistant_readiness["ready"]),
                    "local_status": str(assistant_readiness["status"]),
                    "local_detail": str(assistant_readiness["detail"]),
                    **ctx.installation_profile(ctx.assistant_model_id, ctx.assistant_revision),
                }
            )
            seen_profile_ids.add(ctx.assistant_model_id)

        if ctx.settings.allow_local_dev_auth:
            try:
                _, catalog_specs = load_model_catalog()
            except (OSError, ValueError):
                catalog_specs = ()
            for spec in catalog_specs:
                if spec.model_id in seen_profile_ids:
                    continue
                readiness = local_model_snapshot_status(
                    spec.model_id,
                    revision=spec.revision,
                    app_data_dir=app_data_dir,
                )
                model_profiles.append(
                    {
                        "id": spec.model_id,
                        "label": spec.label,
                        "role": spec.role,
                        "max_tokens": int(spec.default_max_tokens),
                        "quality_gate": spec.quality_gate,
                        "local_ready": bool(readiness["ready"]),
                        "local_status": str(readiness["status"]),
                        "local_detail": str(readiness["detail"]),
                        **ctx.installation_profile(spec.model_id, spec.revision),
                    }
                )
                seen_profile_ids.add(spec.model_id)
                model_ids.append(spec.model_id)

            for drop_in in discover_drop_in_ggufs(app_data_dir=app_data_dir):
                if drop_in.model_id in seen_profile_ids:
                    continue
                readiness = local_model_snapshot_status(
                    drop_in.model_id,
                    app_data_dir=app_data_dir,
                )
                model_profiles.append(
                    {
                        "id": drop_in.model_id,
                        "label": drop_in.label,
                        "role": "custom_local",
                        "max_tokens": int(model_config.get("max_tokens") or 640),
                        "quality_gate": "uncalibrated_custom",
                        "local_ready": bool(readiness["ready"]),
                        "local_status": str(readiness["status"]),
                        "local_detail": str(readiness["detail"]),
                    }
                )
                seen_profile_ids.add(drop_in.model_id)
                model_ids.append(drop_in.model_id)
        knowledge_activation = (
            read_activation(ctx.settings.knowledge_update_root)
            if ctx.settings.knowledge_update_root is not None
            else None
        )
        knowledge_freshness: dict[str, Any] | None = None
        knowledge_freshness_error: str | None = None
        if knowledge_activation is not None:
            try:
                knowledge_freshness = validate_activation_freshness(knowledge_activation)
            except ValueError as exc:
                knowledge_freshness_error = str(exc)
        return {
            "modes": (
                ["baseline", "agronomic_rag", "mock"]
                if ctx.settings.allow_model_id_override
                else ["baseline", "agronomic_rag"]
            ),
            "rag_configs": rag_configs,
            "models": list(dict.fromkeys(str(model_id) for model_id in model_ids if model_id)),
            "model_profiles": model_profiles,
            "prompt_versions": [ctx.settings.prompt_version],
            "default_rag_config": ctx.settings.default_rag_config,
            "network": {
                "mode": ctx.settings.network_mode,
                "external_calls_allowed": ctx.settings.network_mode == "online",
                "telemetry_enabled": ctx.settings.otel_enabled,
            },
            "knowledge_update": {
                "configured": ctx.settings.knowledge_update_root is not None,
                "status": (
                    "expired"
                    if knowledge_freshness_error
                    else "active"
                    if knowledge_activation
                    else "no_active_update"
                    if ctx.settings.knowledge_update_root is not None
                    else "not_configured"
                ),
                "package_id": (knowledge_activation or {}).get("package_id"),
                "previous_package_id": (knowledge_activation or {}).get("previous_package_id"),
                "activated_at": (knowledge_activation or {}).get("activated_at"),
                "operation": (knowledge_activation or {}).get("operation"),
                "release_sequence": (knowledge_activation or {}).get("release_sequence"),
                "highest_release_sequence": (knowledge_activation or {}).get("highest_release_sequence"),
                "expires_at": (knowledge_activation or {}).get("expires_at"),
                "freshness_checked_at": (knowledge_freshness or {}).get("checked_at"),
                "signature_required": (
                    ctx.settings.knowledge_update_root is not None
                    and not ctx.settings.knowledge_update_allow_unsigned
                ),
                "signature_mode": (
                    "threshold_policy"
                    if ctx.settings.knowledge_update_trust_policy is not None
                    else "legacy_single_key"
                    if ctx.settings.knowledge_update_public_key is not None
                    else "unsigned_development"
                    if ctx.settings.knowledge_update_allow_unsigned
                    else "not_configured"
                ),
                "trust_policy_id": (
                    ctx.settings.knowledge_update_trust_policy.policy_id
                    if ctx.settings.knowledge_update_trust_policy is not None
                    else None
                ),
                "trust_policy_sequence": (
                    ctx.settings.knowledge_update_trust_policy.policy_sequence
                    if ctx.settings.knowledge_update_trust_policy is not None
                    else None
                ),
                "trust_policy_threshold": (
                    ctx.settings.knowledge_update_trust_policy.threshold
                    if ctx.settings.knowledge_update_trust_policy is not None
                    else None
                ),
                "trust_policy_sha256": (
                    ctx.settings.knowledge_update_trust_policy.sha256
                    if ctx.settings.knowledge_update_trust_policy is not None
                    else None
                ),
                "startup_validation": (
                    "failed_runtime_freshness"
                    if knowledge_freshness_error
                    else "passed"
                    if knowledge_activation
                    else "not_applicable"
                ),
            },
            "rag_config_control": {
                "operator_managed": not ctx.settings.allow_rag_config_override,
                "client_override_allowed": ctx.settings.allow_rag_config_override,
            },
            "model_control": {
                "operator_managed": not ctx.settings.allow_model_id_override,
                "client_override_allowed": ctx.settings.allow_model_id_override,
            },
        }

    @app.get("/api/knowledge/coverage")
    async def api_knowledge_coverage(request: Request) -> dict[str, Any]:
        ctx.resolve_user(request)
        return canadian_knowledge_coverage()

    @app.get("/api/tools/public-adapter-readiness")
    async def public_adapter_readiness_status() -> dict[str, Any]:
        return public_adapter_readiness(network_mode=ctx.settings.network_mode)

    @app.get("/api/tools/capabilities")
    async def capability_registry_status(surface: str | None = None) -> dict[str, Any]:
        try:
            return capability_registry_view(surface)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tools/{tool_name}")
    async def run_tool(tool_name: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        ctx.resolve_user(request)
        try:
            return run_local_tool(tool_name, payload, network_mode=ctx.settings.network_mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/private-knowledge/inspect")
    async def inspect_ephemeral_private_knowledge(
        request: Request,
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        ctx.require_local_dev_feature(request)
        filename = _safe_filename(str(file.filename or "private-reference"))
        content_type = str(file.content_type or "application/octet-stream").split(";", 1)[0].strip().lower()
        allowed = {"text/plain", "text/markdown", "application/json", "application/pdf"}
        if content_type not in allowed:
            raise HTTPException(
                status_code=422,
                detail="private references must be PDF, plain text, Markdown, or JSON",
            )
        raw = await file.read()
        limit = 5_000_000 if content_type == "application/pdf" else 1_000_000
        if not raw:
            raise HTTPException(status_code=422, detail="private reference is empty")
        if len(raw) > limit:
            raise HTTPException(
                status_code=422,
                detail=f"private reference must be {limit // 1_000_000}MB or smaller",
            )
        scan = _scan_attachment_bytes(
            raw,
            filename=filename,
            content_type=content_type,
            scanner=ctx.ephemeral_private_scanner,
        )
        quality_flags: list[str] = []
        if content_type == "application/pdf":
            text, quality_flags = _extract_pdf_text(raw)
            if not text or "low_text_pdf" in quality_flags:
                return {
                    "schema_version": "open_agronomy_agent.ephemeral_private_knowledge.v1",
                    "filename": filename,
                    "content_type": content_type,
                    "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "parse_status": "blocked",
                    "persisted": False,
                    "training_eligible": False,
                    "retrieval_policy": "context_only",
                    "quality_flags": [*quality_flags, "not_loaded_into_browser_session"],
                    "chunks": [],
                    "scan": scan,
                    "boundary": (
                        "The PDF did not contain enough locally extractable text. OCR is not silently "
                        "attempted and the file was not retained."
                    ),
                }
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise HTTPException(status_code=422, detail="text reference must be UTF-8") from exc
        raw_sha256 = hashlib.sha256(raw).hexdigest()
        chunks = _chunk_ephemeral_private_text(text=text, filename=filename, raw_sha256=raw_sha256)
        return {
            "schema_version": "open_agronomy_agent.ephemeral_private_knowledge.v1",
            "filename": filename,
            "content_type": content_type,
            "raw_sha256": raw_sha256,
            "parse_status": "ready" if chunks else "blocked",
            "persisted": False,
            "training_eligible": False,
            "retrieval_policy": "context_only",
            "quality_flags": quality_flags,
            "chunks": chunks,
            "scan": scan,
            "boundary": (
                "The document was parsed on this device and was not retained by the server. It is "
                "unverified context, never decisive authority. Saved answers may paraphrase it."
            ),
        }

    @app.get("/api/workspace/export")
    async def export_local_workspace(request: Request) -> JSONResponse:
        user = ctx.resolve_user(request)
        workspace = ctx.local_workspace(user)
        fields = ctx.store.list_phase4_field_contexts(workspace["id"])
        field_exports = [
            {
                "field": field,
                "events": ctx.store.list_phase4_field_events(field["id"]),
            }
            for field in fields
        ]
        sessions = [
            ctx.session_response(session)
            for session in ctx.store.list_sessions(include_archived=True)
            if ctx.session_visible_to_user(session, request=request, user=user)
        ]
        payload = {
            "schema_version": "open_agronomy_agent.workspace_export.v1",
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "workspace": {
                "id": workspace["id"],
                "name": workspace["name"],
                "created_at": workspace.get("created_at"),
            },
            "farms": farm_store.list_farms(ctx.store, workspace["id"]),
            "fields": field_exports,
            "sessions": sessions,
            "boundary": (
                "Local workspace export containing private fields, field records, and conversations. "
                "Keep this file private; it is not authorized for public release or training."
            ),
        }
        return JSONResponse(
            content=payload,
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": 'attachment; filename="open-agronomy-workspace.json"',
            },
        )

    @app.post("/api/workspace/backup")
    async def create_workspace_backup(request: Request, background_tasks: BackgroundTasks) -> FileResponse:
        user = ctx.resolve_user(request)
        ctx.local_workspace(user)
        try:
            staging_dir, zip_path, filename = create_workspace_backup_zip(
                store=ctx.store,
                db_path=ctx.settings.db_path,
                artifact_root=ctx.settings.artifact_root,
            )
        except WorkspaceBackupError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=500, detail=f"Workspace backup failed: {exc}") from exc
        background_tasks.add_task(shutil.rmtree, staging_dir, True)
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename=filename,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/api/workspace/restore")
    async def restore_workspace_backup(
        request: Request,
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        ctx.authorize_farm_workspace(request, True, None)
        with tempfile.TemporaryDirectory(prefix="open-agronomy-upload-") as upload_dir:
            uploaded_zip = Path(upload_dir) / "workspace-backup.zip"
            total_bytes = 0
            try:
                with uploaded_zip.open("wb") as handle:
                    while True:
                        chunk = await file.read(64 * 1024)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > MAX_WORKSPACE_BACKUP_UPLOAD_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail="Backup archive exceeds the maximum allowed upload size",
                            )
                        handle.write(chunk)
            finally:
                await file.close()
            if total_bytes == 0:
                raise HTTPException(status_code=400, detail="Uploaded backup archive is empty")
            try:
                return restore_workspace_backup_zip(
                    store=ctx.store,
                    db_path=ctx.settings.db_path,
                    artifact_root=ctx.settings.artifact_root,
                    zip_path=uploaded_zip,
                )
            except WorkspaceBackupError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
