"""FastAPI application factory for the local-first Open Agronomy Agent workspace."""

from __future__ import annotations

import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from agronomy_agent.agent import load_model_config
from agronomy_agent.inference import (
    LlamaServerManager,
    load_model_catalog,
    resolve_external_llm_base_url,
)
from agronomy_agent.runtime_profiles import load_runtime_profile_registry
from agronomy_agent.server.auth import csrf_token_from_session_cookie, requires_cookie_csrf
from agronomy_agent.server.deps import AppContext, run_corpus_audit
from agronomy_agent.server.farm_routes import register_farm_routes
from agronomy_agent.server.field_data_routes import register_field_data_routes
from agronomy_agent.server.field_import_routes import register_field_import_routes
from agronomy_agent.server.imagery_job_routes import register_imagery_job_routes
from agronomy_agent.server.local_origin import development_origin_error, loopback_origin
from agronomy_agent.server.map_analysis_routes import register_map_analysis_routes
from agronomy_agent.server.observability import log_request, request_id
from agronomy_agent.server.routers.fields import (
    build_field_write_payload,
    register_field_routes,
)
from agronomy_agent.server.routers.geo import (
    geo_priors_for_location as _geo_priors_for_location,
    present_geo_label as _present_geo_label,
    present_geo_priors as _present_geo_priors,
    register_geo_routes,
)
from agronomy_agent.server.routers.sessions import register_session_routes
from agronomy_agent.server.routers.system import register_system_routes
from agronomy_agent.server.services.chat_service import (
    _build_llm_generator,
    _session_turn_guard,
    preview_turn_readiness,
    register_managed_llama_server_manager,
    run_turn,
    stop_managed_llama_server_manager,
)
from agronomy_agent.server.services.geospatial_service import (
    REGION_LAYERS,
    intersect_region_layers,
    official_layer_status,
    parse_boundary_upload,
)
from agronomy_agent.server.services.model_installation import ModelInstallation
from agronomy_agent.server.services.tool_service import capability_registry_view
from agronomy_agent.server.settings import ServerSettings, build_settings
from agronomy_agent.server.storage.db import build_trace_store
from agronomy_agent.server.storage.field_context_store import recover_interrupted as recover_field_enrichment_jobs
from agronomy_agent.server.storage.imagery_job_store import recover_interrupted as recover_imagery_jobs


def _corpus_audit(settings: ServerSettings, store: Any) -> str:
    return run_corpus_audit(settings, store)


def _demo_model_policy(active_model_id: str) -> str:
    return (
        f"The active release profile uses {active_model_id}. Change the default "
        "only after a candidate passes the current release gate and preserves "
        "the local/open deployment contract."
    )


def create_app(settings: ServerSettings | None = None) -> FastAPI:
    settings = settings or build_settings()
    runtime_profiles = load_runtime_profile_registry()
    signed_update_selected = settings.knowledge_update_root is not None
    if (
        not signed_update_selected
        and settings.default_rag_config not in runtime_profiles.selectable_rag_configs
    ):
        raise ValueError(
            "default RAG configuration is not an active registered runtime profile: "
            f"{settings.default_rag_config}"
        )
    selectable_runtime_rag_configs = tuple(
        dict.fromkeys(
            [
                *([settings.default_rag_config] if signed_update_selected else []),
                *runtime_profiles.selectable_rag_configs,
            ]
        )
    )
    capability_preflight = capability_registry_view()
    if (capability_preflight.get("preflight") or {}).get("status") != "passed":
        raise RuntimeError(
            "capability registry preflight failed: "
            + json.dumps((capability_preflight.get("preflight") or {}).get("issues") or [])
        )

    store = build_trace_store(settings)
    settings = replace(
        settings,
        local_dev_origins=tuple(loopback_origin(value) for value in settings.local_dev_origins),
        corpus_audit_id=_corpus_audit(settings, store),
    )

    runtime_model_config = load_model_config(settings.model_config_path)
    serving_model_id = str(runtime_model_config.get("serving_model_id") or settings.default_model_id)
    assistant_model_id = str(runtime_model_config.get("assistant_model_id") or "")
    serving_revision = str(runtime_model_config.get("model_revision") or "").strip() or None
    assistant_revision = str(runtime_model_config.get("assistant_model_revision") or "").strip() or None
    answer_model_revisions = {serving_model_id: serving_revision}
    if assistant_model_id:
        answer_model_revisions.setdefault(assistant_model_id, assistant_revision)
    operator_model_ids = {
        str(model_id)
        for model_id in (
            runtime_model_config.get("serving_model_id"),
            runtime_model_config.get("model_id"),
            runtime_model_config.get("assistant_model_id"),
        )
        if model_id
    }
    if settings.allow_local_dev_auth:
        try:
            _, catalog_specs = load_model_catalog()
            for spec in catalog_specs:
                answer_model_revisions.setdefault(spec.model_id, spec.revision)
                operator_model_ids.add(spec.model_id)
        except (OSError, ValueError):
            pass

    configured_backend = os.getenv(
        "AGRONOMY_AGENT_MODEL_BACKEND",
        str(runtime_model_config.get("backend") or "llama_server"),
    ).strip().lower()
    llama_server_manager = LlamaServerManager(app_data_dir=settings.resolved_app_data_dir)
    register_managed_llama_server_manager(
        llama_server_manager,
        app_data_dir=settings.resolved_app_data_dir,
    )

    ctx = AppContext(
        settings=settings,
        store=store,
        runtime_model_config=runtime_model_config,
        serving_model_id=serving_model_id,
        assistant_model_id=assistant_model_id,
        serving_revision=serving_revision,
        assistant_revision=assistant_revision,
        answer_model_revisions=answer_model_revisions,
        operator_model_ids=operator_model_ids,
        selectable_runtime_rag_configs=selectable_runtime_rag_configs,
        model_installation=ModelInstallation(app_data_dir=settings.resolved_app_data_dir),
        model_installation_local=settings.allow_local_dev_auth
        and not resolve_external_llm_base_url()
        and (configured_backend in {"llama_server", "llama_server_local", "local", "native"}),
        job_execution={
            "backend": "database-recorded",
            "database_backend": settings.database_backend,
            "fail_open": False,
            "scope": "application_private",
        },
        llama_server_manager=llama_server_manager,
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        register_managed_llama_server_manager(
            llama_server_manager,
            app_data_dir=settings.resolved_app_data_dir,
        )
        should_warm = bool(getattr(fastapi_app.state, "warm_model", False)) or (
            os.getenv("AGRONOMY_AGENT_WARM_MODEL", "").strip().lower() in {"1", "true", "yes", "on"}
        )
        if should_warm and not llama_server_manager.is_running:
            _build_llm_generator(
                serving_model_id,
                runtime_model_config,
                settings.model_config_path,
                server_manager=llama_server_manager,
                app_data_dir=settings.resolved_app_data_dir,
            ).warmup()
        try:
            yield
        finally:
            stop_managed_llama_server_manager(
                app_data_dir=settings.resolved_app_data_dir,
                manager=llama_server_manager,
            )

    app = FastAPI(title="Open Agronomy Agent", lifespan=lifespan)
    app.state.trace_store = store
    app.state.app_context = ctx
    app.state.llama_server_manager = llama_server_manager
    app.state.warm_model = False
    app.state.local_pairing_consumed = False

    @app.middleware("http")
    async def enforce_cookie_csrf(request: Request, call_next: Any) -> Any:
        if not requires_cookie_csrf(request):
            return await call_next(request)
        try:
            expected = csrf_token_from_session_cookie(
                str(request.cookies.get("agronomy_session") or ""),
                settings=settings,
            )
        except (json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            return JSONResponse(status_code=401, content={"detail": f"invalid session: {exc}"})
        observed = request.headers.get("x-csrf-token") or request.headers.get("x-agronomy-csrf-token")
        if not observed or not hmac.compare_digest(str(observed), expected):
            return JSONResponse(
                status_code=403,
                content={"detail": "CSRF token is required for cookie-authenticated unsafe requests"},
            )
        return await call_next(request)

    @app.middleware("http")
    async def enforce_development_origin(request: Request, call_next: Any) -> Any:
        if settings.allow_local_dev_auth:
            error = development_origin_error(request, settings.local_dev_origins)
            if error:
                return JSONResponse(status_code=403, content={"detail": error})
        return await call_next(request)

    @app.middleware("http")
    async def structured_access_log(request: Request, call_next: Any) -> Any:
        request_id_value = request_id(request)
        started_at = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            if settings.structured_access_logs:
                log_request(
                    request=request,
                    request_id_value=request_id_value,
                    status_code=500,
                    started_at=started_at,
                    error_type=exc.__class__.__name__,
                )
            raise
        response.headers["X-Request-ID"] = request_id_value
        if settings.structured_access_logs:
            log_request(
                request=request,
                request_id_value=request_id_value,
                status_code=response.status_code,
                started_at=started_at,
            )
        return response

    recover_field_enrichment_jobs(store)
    recover_imagery_jobs(store)

    def normalize_field(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return build_field_write_payload(ctx, payload, **kwargs)

    register_system_routes(app, ctx)
    register_geo_routes(app, ctx)
    register_map_analysis_routes(app, settings)
    register_field_routes(app, ctx)
    register_field_data_routes(app, store=store, settings=settings, authorize=ctx.authorize_field)
    register_farm_routes(
        app,
        store=store,
        settings=settings,
        workspace_authorize=ctx.authorize_farm_workspace,
        field_authorize=ctx.authorize_field,
        normalize_field=normalize_field,
    )
    register_field_import_routes(
        app,
        store=store,
        authorize=ctx.authorize_farm_workspace,
        parse=parse_boundary_upload,
        normalize=normalize_field,
    )
    register_imagery_job_routes(app, store=store, settings=settings, authorize=ctx.authorize_field)
    register_session_routes(app, ctx)

    if settings.static_dir is not None and settings.static_dir.exists():
        app.mount("/", StaticFiles(directory=str(settings.static_dir), html=True), name="frontend")

    return app


__all__ = [
    "create_app",
    "build_trace_store",
    "REGION_LAYERS",
    "intersect_region_layers",
    "official_layer_status",
    "preview_turn_readiness",
    "run_turn",
    "_session_turn_guard",
    "_corpus_audit",
    "_demo_model_policy",
    "_geo_priors_for_location",
    "_present_geo_label",
    "_present_geo_priors",
]
