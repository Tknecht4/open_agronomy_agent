"""Local session, turn readiness, streaming turn execution, feedback, and replay routes."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import nullcontext
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from agronomy_agent.agent import LocalModelSnapshotUnavailable
from agronomy_agent.server.deps import AppContext, answer_time_knowledge_coverage, hash_payload
from agronomy_agent.server.routers.fields import authorize_turn_field_context, field_metadata
from agronomy_agent.server.schemas import (
    CreateSessionRequest,
    CreateTurnRequest,
    FeedbackRequest,
    ReplayRequest,
    SessionUpdateRequest,
    TurnReadinessRequest,
    TurnReadinessResponse,
)
from agronomy_agent.server.services.chat_service import (
    ConversationOperationConflict,
    _session_turn_guard,
    preview_turn_readiness,
    run_turn,
)
from agronomy_agent.server.services.conversation_scope import (
    ConversationScopeError,
    bind_conversation_context,
    identity as conversation_identity,
)
from agronomy_agent.server.services.replay_service import replay_turn
from agronomy_agent.server.trace_timer import TraceProfiler

STREAM_PROGRESS_STAGE_COPY: dict[str, dict[str, Any]] = {
    "agent.route.classify": {
        "label": "Routing agronomic question",
        "detail": "Classified topic, risk, and answer boundary before retrieval.",
        "progress": 18,
        "category": "routing",
    },
    "agent.tools.public_adapters": {
        "label": "Checking public sources",
        "detail": "Ran configured field-context source checks such as soil, weather, crop-cover, ET, or crop statistics.",
        "progress": 30,
        "category": "public sources",
    },
    "agent.tools.public_label_adapter": {
        "label": "Checking product source",
        "detail": "Checked public product metadata when the question included a product, ingredient, or registration clue.",
        "progress": 34,
        "category": "public sources",
    },
    "agent.tools.public_source_cards": {
        "label": "Checking public guidance cards",
        "detail": "Matched deterministic public guidance lanes for disease, economics, conservation, records, or storage context.",
        "progress": 38,
        "category": "public sources",
    },
    "agent.rag.lexical_search": {
        "label": "Retrieving local guidance",
        "detail": "Searched the local public-domain RAG corpus for evidence to support the answer.",
        "progress": 46,
        "category": "retrieval",
    },
    "agent.kg.search": {
        "label": "Checking knowledge graph",
        "detail": "Looked for graph context connected to the routed agronomy topic.",
        "progress": 50,
        "category": "retrieval",
    },
    "agent.tools.run_guard_notes": {
        "label": "Running guard checks",
        "detail": "Applied deterministic agronomy boundaries for labels, rates, diagnosis, weather, and missing field evidence.",
        "progress": 56,
        "category": "guard checks",
    },
    "agent.context.pack": {
        "label": "Building answer context",
        "detail": "Packed map context, retrieved evidence, graph hints, public-source notes, and field details for the local model.",
        "progress": 64,
        "category": "context",
    },
    "agent.prompt.build_messages": {
        "label": "Preparing local model input",
        "detail": "Prepared the final local-model input without exposing hidden prompt text in the UI.",
        "progress": 70,
        "category": "context",
    },
    "model.queue_wait": {
        "label": "Checking local model queue",
        "detail": "Verified the local generation queue is inside the configured wait budget.",
        "progress": 74,
        "category": "model",
    },
    "model.load_or_reuse": {
        "label": "Loading local model",
        "detail": "Loaded or reused the configured local model for this answer.",
        "progress": 78,
        "category": "model",
    },
    "model.decode_stream": {
        "label": "Generating answer locally",
        "detail": "Generated the draft answer on the local model.",
        "progress": 84,
        "category": "model",
    },
    "agent.answer.postprocess": {
        "label": "Formatting evidence",
        "detail": "Converted the draft into the public answer contract with evidence cards and missing-data prompts.",
        "progress": 88,
        "category": "answer",
    },
    "agent.answer.leak_check": {
        "label": "Checking answer boundaries",
        "detail": "Checked the answer for hidden prompt leakage and unsupported internal wording.",
        "progress": 90,
        "category": "answer",
    },
    "thread.persist_trace": {
        "label": "Saving trace",
        "detail": "Saved the answer, evidence trace, and metrics for review.",
        "progress": 91,
        "category": "trace",
    },
}


def _chunk_text_for_stream(value: str, *, chunk_size: int = 120) -> list[str]:
    if not value:
        return []
    if chunk_size <= 0:
        return [value]
    return [value[index : index + chunk_size] for index in range(0, len(value), chunk_size)]


def _stream_progress_event_from_span(
    span: dict[str, Any],
    *,
    started: float,
    emitted_stages: set[str],
) -> dict[str, Any] | None:
    stage = str(span.get("stage") or "")
    copy = STREAM_PROGRESS_STAGE_COPY.get(stage)
    if not copy or stage in emitted_stages:
        return None
    status = str(span.get("status") or "ok")
    if status == "skipped":
        return None
    emitted_stages.add(stage)
    duration_ms = span.get("duration_ms")
    label = str(copy["label"])
    detail = str(copy["detail"])
    if status == "error":
        label = f"{label} needs attention"
        detail = "That backend stage reported an error; the final answer should show the missing evidence or failure boundary."
    return {
        "label": label,
        "detail": detail,
        "progress": copy["progress"],
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "stage_id": stage,
        "stage_status": status,
        "duration_ms": duration_ms,
        "category": copy["category"],
    }


def _stream_field_context_detail(payload: CreateTurnRequest) -> str:
    field_context = payload.session_context.get("field_context") if isinstance(payload.session_context, dict) else None
    if not isinstance(field_context, dict):
        return "Preparing the user question; no map field context was attached to this request."
    context_bits = []
    if field_context.get("representative_point"):
        context_bits.append("representative point")
    if field_context.get("geometry"):
        context_bits.append("field geometry")
    if field_context.get("regional_intersections"):
        context_bits.append("regional intersections")
    if field_context.get("selected_upload_feature"):
        context_bits.append("selected upload feature")
    if not context_bits:
        context_bits.append("field notes")
    return f"Preparing {', '.join(context_bits)} for retrieval, public-source checks, and trace capture."


def _merge_context(base: dict[str, Any] | None, updates: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base or {})
    merged.update({key: value for key, value in updates.items() if value is not None})
    return merged


def _turn_operation_hash(payload: CreateTurnRequest) -> str:
    excluded = {"client_operation_id", "readiness_binding"}
    if payload.imagery_job_id is None:
        excluded.add("imagery_job_id")
    return hash_payload(payload.model_dump(mode="json", exclude=excluded))


def _persistable_turn_context(session_context: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(session_context, dict):
        return session_context
    persisted = dict(session_context)
    persisted.pop("workspace_retrieved_docs", None)
    persisted.pop("ephemeral_private_source_summary", None)
    if isinstance(persisted.get("field_context"), dict):
        persisted["field_context"] = dict(persisted["field_context"])
        for name in ("field_history", "field_answer_history", "field_data", "imagery_observation"):
            persisted["field_context"].pop(name, None)
    return persisted


def register_session_routes(app: FastAPI, ctx: AppContext) -> None:
    def bind_turn_context(session: dict[str, Any], incoming: dict[str, Any] | None) -> dict[str, Any]:
        try:
            return bind_conversation_context(
                session.get("context"),
                incoming,
                has_turns=ctx.store.count_session_turns(session["session_id"]) > 0,
            )
        except ConversationScopeError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "conversation_scope_mismatch", "boundary": str(exc)},
            ) from exc

    def turn_readiness_for_context(
        session_id: str | None,
        context: dict[str, Any] | None,
        expected_binding: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        import agronomy_agent.server.app as app_module

        preview_fn = getattr(app_module, "preview_turn_readiness", preview_turn_readiness)
        result = preview_fn(
            store=ctx.store,
            settings=ctx.settings,
            session_id=session_id,
            session_context=context,
            **{key: kwargs[key] for key in ("message", "mode", "model_id", "rag_config", "max_tokens", "trace_options")},
        )
        if expected_binding is not None and result["readiness_binding"] != expected_binding:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "turn_readiness_stale",
                    "boundary": "Question, field or conversation context changed after planning. Check readiness again before asking.",
                },
            )
        return result

    def _guard(session_id: str) -> Any:
        import agronomy_agent.server.app as app_module

        guard_fn = getattr(app_module, "_session_turn_guard", _session_turn_guard)
        return guard_fn(ctx.store, session_id)

    def run_turn_with_persisted_context(
        *,
        session_id: str,
        incoming_context: dict[str, Any],
        owner_id: str,
        request: Request,
        readiness_binding: str | None = None,
        imagery_job_id: uuid.UUID | None = None,
        **turn_kwargs: Any,
    ) -> dict[str, Any]:
        import agronomy_agent.server.app as app_module

        run_turn_fn = getattr(app_module, "run_turn", run_turn)
        with _guard(session_id):
            operation_id = turn_kwargs.get("client_operation_id")
            operation_hash = turn_kwargs.get("operation_request_sha256")
            if operation_id and operation_hash and ctx.store.get_turn_operation(session_id, operation_id):
                return run_turn_fn(store=ctx.store, session_id=session_id, session_context=None, **turn_kwargs)
            latest = ctx.store.get_session(session_id, include_turns=False)
            if latest is None:
                raise ValueError("session not found")
            authorized_context = authorize_turn_field_context(
                ctx,
                request,
                bind_turn_context(latest, incoming_context),
                imagery_job_id=imagery_job_id,
            )
            if readiness_binding is not None:
                turn_readiness_for_context(
                    session_id, authorized_context, expected_binding=readiness_binding, **turn_kwargs
                )
            context_update = _persistable_turn_context(authorized_context)
            result = run_turn_fn(
                store=ctx.store,
                session_id=session_id,
                session_context=authorized_context,
                **turn_kwargs,
            )
            if context_update and not result.get("operation_replayed"):
                ctx.store.update_session(
                    session_id,
                    include_turns=False,
                    context=ctx.context_with_session_owner(
                        _merge_context(latest.get("context"), context_update),
                        owner_id,
                    ),
                )
            return result

    @app.get("/api/sessions")
    async def list_sessions(
        request: Request,
        include_archived: bool = False,
        include_turns: bool = True,
    ) -> list[dict[str, Any]]:
        user = ctx.resolve_user(request)
        sessions = (
            ctx.store.list_sessions(include_archived=include_archived)
            if include_turns
            else ctx.store.list_sessions(include_archived=include_archived, include_turns=False)
        )
        visible = [
            ctx.session_response(session)
            for session in sessions
            if ctx.session_visible_to_user(session, request=request, user=user)
        ]
        if not include_turns:
            for session in visible:
                session["turns_included"] = False
        return visible

    @app.post("/api/sessions")
    async def create_session(payload: CreateSessionRequest, request: Request) -> dict[str, Any]:
        user = ctx.resolve_user(request)
        context = payload.context.model_dump()
        try:
            declared_scope, _ = conversation_identity(context)
        except ConversationScopeError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "conversation_scope_mismatch", "boundary": str(exc)},
            ) from exc
        if declared_scope:
            context = bind_turn_context({"session_id": "", "context": {}}, context)
            context = _persistable_turn_context(authorize_turn_field_context(ctx, request, context)) or {}
        session = ctx.store.create_session(
            title=payload.title,
            user_pseudonym=payload.user_pseudonym,
            tags=payload.tags,
            context=ctx.context_with_session_owner(context, str(user["id"])),
            consent=payload.consent.model_dump(),
        )
        return ctx.session_response(session)

    @app.get("/api/sessions/{session_id}")
    async def load_session(session_id: str, request: Request) -> dict[str, Any]:
        session, _ = ctx.require_owned_session(request, session_id)
        return ctx.session_response(session)

    def _patch_session_serialized(
        session_id: str, payload: SessionUpdateRequest, request: Request
    ) -> dict[str, Any]:
        with _guard(session_id):
            session, user = ctx.require_owned_session(request, session_id)
            merged_context = None
            if payload.context:
                merged_context = ctx.context_with_session_owner(
                    _persistable_turn_context(
                        authorize_turn_field_context(
                            ctx,
                            request,
                            bind_turn_context(session, payload.context.model_dump(exclude_unset=True)),
                        )
                    )
                    or {},
                    str(user["id"]),
                )
            updated = ctx.store.update_session(
                session_id,
                title=payload.title,
                user_pseudonym=payload.user_pseudonym,
                tags=payload.tags,
                context=merged_context,
                consent=payload.consent.model_dump() if payload.consent else None,
                archived=payload.archived,
                status=payload.status,
            )
            return ctx.session_response(updated or session)

    @app.patch("/api/sessions/{session_id}")
    async def patch_session(session_id: str, payload: SessionUpdateRequest, request: Request) -> dict[str, Any]:
        return await asyncio.to_thread(_patch_session_serialized, session_id, payload, request)

    @app.post("/api/turn-readiness", response_model=TurnReadinessResponse)
    def turn_readiness(payload: TurnReadinessRequest, request: Request) -> dict[str, Any]:
        user = ctx.resolve_user(request)
        turn = payload.turn
        ctx.runtime_mode(turn.mode)
        selected_model_id = ctx.runtime_model_id(turn.model_id, mode=turn.mode)
        selected_rag_config = ctx.runtime_rag_config(turn.rag_config)
        with _guard(payload.session_id) if payload.session_id else nullcontext():
            if payload.session_id:
                session, _ = ctx.require_owned_session(request, payload.session_id, user=user, include_turns=False)
                context = bind_turn_context(session, turn.session_context)
            else:
                try:
                    context = bind_conversation_context({}, turn.session_context, has_turns=False)
                except ConversationScopeError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "conversation_scope_mismatch", "boundary": str(exc)},
                    ) from exc
            context = authorize_turn_field_context(ctx, request, context, imagery_job_id=turn.imagery_job_id)
            result = turn_readiness_for_context(
                payload.session_id,
                context,
                message=turn.message,
                mode=turn.mode,
                model_id=selected_model_id,
                rag_config=selected_rag_config,
                max_tokens=turn.max_tokens,
                trace_options=turn.trace_options.model_dump(),
            )
        return {**result, "request_id": str(payload.request_id)}

    @app.post("/api/sessions/{session_id}/turns")
    async def create_turn(
        session_id: str,
        payload: CreateTurnRequest,
        request: Request,
    ) -> dict[str, Any]:
        session, user = ctx.require_owned_session(request, session_id, include_turns=False)
        if payload.mode not in {"baseline", "agronomic_rag", "mock"}:
            raise HTTPException(status_code=400, detail="invalid mode")
        ctx.runtime_mode(payload.mode)
        selected_rag_config = ctx.runtime_rag_config(payload.rag_config)
        selected_model_id = ctx.runtime_model_id(payload.model_id, mode=payload.mode)
        operation_id = str(payload.client_operation_id) if payload.client_operation_id else None
        operation_hash = _turn_operation_hash(payload) if operation_id else None
        existing_operation = ctx.store.get_turn_operation(session_id, operation_id) if operation_id else None
        if existing_operation and existing_operation["request_sha256"] != operation_hash:
            raise HTTPException(
                status_code=409,
                detail={"code": "operation_conflict", "message": "client operation ID was reused with different request data"},
            )
        if existing_operation is None:
            authorized_context = await asyncio.to_thread(
                authorize_turn_field_context,
                ctx,
                request,
                bind_turn_context(session, payload.session_context),
                imagery_job_id=payload.imagery_job_id,
            )
            if payload.readiness_binding is not None:
                turn_readiness_for_context(
                    session_id,
                    authorized_context,
                    expected_binding=payload.readiness_binding,
                    message=payload.message,
                    mode=payload.mode,
                    model_id=selected_model_id,
                    rag_config=selected_rag_config,
                    max_tokens=payload.max_tokens,
                    trace_options=payload.trace_options.model_dump(),
                )

        profiler = TraceProfiler()
        try:
            result = await asyncio.to_thread(
                run_turn_with_persisted_context,
                settings=ctx.settings,
                session_id=session_id,
                incoming_context=payload.session_context,
                owner_id=str(user["id"]),
                request=request,
                readiness_binding=payload.readiness_binding,
                imagery_job_id=payload.imagery_job_id,
                message=payload.message,
                mode=payload.mode,
                model_id=selected_model_id,
                rag_config=selected_rag_config,
                max_tokens=payload.max_tokens,
                trace_options=payload.trace_options.model_dump(),
                profiler=profiler,
                client_operation_id=operation_id,
                operation_request_sha256=operation_hash,
            )
        except ConversationOperationConflict as exc:
            raise HTTPException(status_code=409, detail={"code": "operation_conflict", "message": str(exc)}) from exc
        except LocalModelSnapshotUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": exc.code, "message": exc.public_message},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=404 if "session not found" in str(exc) else 400,
                detail=str(exc),
            )
        turn = result.get("turn") if isinstance(result, dict) else None
        if not isinstance(turn, dict):
            raise HTTPException(status_code=500, detail="turn persistence failed")
        turn["knowledge_coverage"] = answer_time_knowledge_coverage(turn.get("trace"))
        return {"turn_id": result["turn_id"], "turn": turn}

    @app.post("/api/sessions/{session_id}/turns/stream")
    async def create_turn_stream(
        session_id: str,
        payload: CreateTurnRequest,
        request: Request,
    ) -> StreamingResponse:
        session, user = ctx.require_owned_session(request, session_id, include_turns=False)
        if payload.mode not in {"baseline", "agronomic_rag", "mock"}:
            raise HTTPException(status_code=400, detail="invalid mode")
        ctx.runtime_mode(payload.mode)
        selected_rag_config = ctx.runtime_rag_config(payload.rag_config)
        selected_model_id = ctx.runtime_model_id(payload.model_id, mode=payload.mode)
        operation_id = str(payload.client_operation_id) if payload.client_operation_id else None
        operation_hash = _turn_operation_hash(payload) if operation_id else None
        existing_operation = ctx.store.get_turn_operation(session_id, operation_id) if operation_id else None
        if existing_operation and existing_operation["request_sha256"] != operation_hash:
            raise HTTPException(
                status_code=409,
                detail={"code": "operation_conflict", "message": "client operation ID was reused with different request data"},
            )
        if existing_operation is None:
            authorized_context = await asyncio.to_thread(
                authorize_turn_field_context,
                ctx,
                request,
                bind_turn_context(session, payload.session_context),
                imagery_job_id=payload.imagery_job_id,
            )
            if payload.readiness_binding is not None:
                turn_readiness_for_context(
                    session_id,
                    authorized_context,
                    expected_binding=payload.readiness_binding,
                    message=payload.message,
                    mode=payload.mode,
                    model_id=selected_model_id,
                    rag_config=selected_rag_config,
                    max_tokens=payload.max_tokens,
                    trace_options=payload.trace_options.model_dump(),
                )
        model_id = None if payload.mode == "mock" else selected_model_id

        async def event_stream() -> Any:
            def sse(event_name: str, data: dict[str, Any]) -> str:
                return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"

            loop = asyncio.get_running_loop()
            progress_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

            def on_span(span: Any) -> None:
                if span.stage not in STREAM_PROGRESS_STAGE_COPY:
                    return
                loop.call_soon_threadsafe(progress_queue.put_nowait, span.as_record())

            profiler = TraceProfiler(on_span=on_span)
            emitted_stages: set[str] = set()
            yield sse(
                "progress.step",
                {
                    "label": "Preparing field context",
                    "detail": _stream_field_context_detail(payload),
                    "progress": 8,
                    "elapsed_ms": 0,
                    "stage_id": "request.field_context",
                    "stage_status": "ok",
                    "category": "field context",
                },
            )

            started = time.perf_counter()
            task = asyncio.create_task(
                asyncio.to_thread(
                    run_turn_with_persisted_context,
                    settings=ctx.settings,
                    session_id=session_id,
                    incoming_context=payload.session_context,
                    owner_id=str(user["id"]),
                    request=request,
                    readiness_binding=payload.readiness_binding,
                    imagery_job_id=payload.imagery_job_id,
                    message=payload.message,
                    mode=payload.mode,
                    model_id=model_id,
                    rag_config=selected_rag_config,
                    max_tokens=payload.max_tokens,
                    trace_options=payload.trace_options.model_dump(),
                    profiler=profiler,
                    client_operation_id=operation_id,
                    operation_request_sha256=operation_hash,
                )
            )
            heartbeat_count = 0
            while not task.done():
                try:
                    span_record = await asyncio.wait_for(progress_queue.get(), timeout=0.8)
                    progress_event = _stream_progress_event_from_span(
                        span_record, started=started, emitted_stages=emitted_stages
                    )
                    if progress_event:
                        yield sse("progress.step", progress_event)
                except TimeoutError:
                    elapsed = time.perf_counter() - started
                    heartbeat_count += 1
                    yield sse(
                        "progress.heartbeat",
                        {
                            "label": "Working locally",
                            "detail": "The backend is still running the current stage; no field data has left this local server.",
                            "progress": min(88, 18 + heartbeat_count * 4),
                            "elapsed_ms": int(elapsed * 1000),
                            "stage_id": "backend.heartbeat",
                            "stage_status": "running",
                            "category": "local runtime",
                        },
                    )
                    continue

            try:
                result = task.result()
            except ConversationOperationConflict as exc:
                yield sse(
                    "error",
                    {
                        "code": "operation_conflict",
                        "message": str(exc),
                        "label": "Request conflict",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
                return
            except LocalModelSnapshotUnavailable as exc:
                yield sse(
                    "error",
                    {
                        "code": exc.code,
                        "message": exc.public_message,
                        "label": "Model setup required",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
                return
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                yield sse(
                    "error",
                    {
                        "code": detail.get("code") or "request_rejected",
                        "message": detail.get("boundary") or detail.get("message") or str(exc.detail),
                        "label": "Request rejected",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
                return
            except Exception as exc:
                failure_id = uuid.uuid4().hex
                logging.getLogger(__name__).error(
                    "saved_turn_generation_failed failure_id=%s exception_type=%s",
                    failure_id,
                    type(exc).__name__,
                )
                yield sse(
                    "error",
                    {
                        "code": "generation_failed",
                        "failure_id": failure_id,
                        "message": "Unable to complete this request. Refresh the conversation before retrying.",
                        "label": "Generation failed",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
                return

            turn_id = result.get("turn_id")
            if not turn_id:
                yield sse(
                    "error",
                    {
                        "message": "turn persistence failed",
                        "label": "Generation failed",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
                return
            turn = result["turn"] if isinstance(result.get("turn"), dict) else {}
            answer = str(turn.get("answer") or "")
            turn["knowledge_coverage"] = answer_time_knowledge_coverage(turn.get("trace"))

            while not progress_queue.empty():
                progress_event = _stream_progress_event_from_span(
                    progress_queue.get_nowait(), started=started, emitted_stages=emitted_stages
                )
                if progress_event:
                    yield sse("progress.step", progress_event)

            elapsed_ms = int((time.perf_counter() - started) * 1000)
            yield sse(
                "progress.step",
                {
                    "label": "Writing answer",
                    "detail": "Streaming the final answer into the chat panel.",
                    "progress": 92,
                    "elapsed_ms": elapsed_ms,
                    "stage_id": "ui.stream_response",
                    "stage_status": "ok",
                    "category": "answer",
                },
            )
            for chunk in _chunk_text_for_stream(answer, chunk_size=64):
                yield sse("generation.token", {"token": chunk, "turn_id": turn_id, "elapsed_ms": elapsed_ms})
                await asyncio.sleep(0.01)
            yield sse(
                "progress.step",
                {
                    "label": "Answer ready",
                    "detail": "Answer, trace, and evidence cards are saved.",
                    "progress": 100,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "stage_id": "answer.completed",
                    "stage_status": "ok",
                    "category": "answer",
                },
            )
            yield sse("answer.completed", {"turn_id": turn_id, "turn": turn})

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.get("/api/sessions/{session_id}/events")
    async def stream_session_events(
        session_id: str,
        request: Request,
        since_id: int | None = Query(default=None),
        block_ms: int = Query(default=0, ge=0, le=120000),
    ):
        ctx.require_owned_session(request, session_id)

        async def event_generator() -> Any:
            cursor = since_id
            while True:
                emitted = 0
                for event in ctx.store.list_events(session_id, cursor):
                    cursor = event["id"]
                    payload = json.dumps(event["payload"], ensure_ascii=False)
                    yield f"event: {event['event_name']}\nid: {event['id']}\ndata: {payload}\n\n"
                    emitted += 1
                if block_ms <= 0 or emitted == 0:
                    break
                await asyncio.sleep(block_ms / 1000)

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    @app.post("/api/feedback")
    async def submit_feedback(payload: FeedbackRequest, request: Request) -> dict[str, Any]:
        ctx.require_owned_session(request, payload.session_id)
        turn = ctx.store.get_turn(payload.turn_id)
        if not turn:
            raise HTTPException(status_code=404, detail="turn not found")
        if str(turn.get("session_id") or "") != payload.session_id:
            raise HTTPException(status_code=404, detail="turn not found in session")
        saved = ctx.store.set_feedback(payload.session_id, payload.turn_id, payload.model_dump())
        return {"status": "ok", "feedback": saved}

    @app.post("/api/replay")
    async def replay(payload: ReplayRequest, request: Request) -> dict[str, Any]:
        base_turn = ctx.store.get_turn(payload.base_turn_id)
        if not base_turn:
            raise HTTPException(status_code=404, detail="turn not found")
        session, user = ctx.require_owned_session(
            request, str(base_turn.get("session_id") or ""), include_turns=False
        )
        replay_context = bind_turn_context(session, payload.override_session_context)
        scope, _ = conversation_identity(replay_context)
        for server_key in (
            "field_access_authorized",
            "field_access_workspace_id",
            "field_record_updated_at",
            "workspace_retrieved_docs",
            "ephemeral_private_source_summary",
        ):
            replay_context.pop(server_key, None)
        if scope.startswith("field:"):
            field_id = scope.removeprefix("field:")
            field_record = ctx.store.get_phase4_field_context(field_id)
            if not field_record:
                raise HTTPException(status_code=404, detail="field context not found")
            ctx.require_workspace(user, field_record["workspace_id"])
            if field_metadata(field_record).get("kind") == "map_field":
                receipt = ((base_turn.get("trace") or {}).get("metadata") or {}).get("field_context_compiler") or {}
                uses_saved_imagery = (
                    payload.pipeline in {"full", "answer_only"}
                    and (payload.mode or (base_turn.get("system_state") or {}).get("mode")) == "agronomic_rag"
                )
                if uses_saved_imagery and receipt.get("imagery_comparison"):
                    raise HTTPException(409, "The imagery comparison used by this saved answer has been retired.")
                imagery = receipt.get("imagery_observation") if uses_saved_imagery else None
                replay_context = await asyncio.to_thread(
                    authorize_turn_field_context,
                    ctx,
                    request,
                    replay_context,
                    imagery_job_id=imagery["job_id"] if imagery else None,
                    imagery_result_sha256=imagery["result_sha256"] if imagery else None,
                )
            else:
                if (payload.override_session_context or {}).get("field_context") is not None:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "field_context_snapshot_mismatch",
                            "boundary": "Replay field snapshots must be loaded from the saved field.",
                        },
                    )
                replay_context.update(
                    {
                        "field_context": field_record,
                        "field_access_authorized": True,
                        "field_access_workspace_id": field_record["workspace_id"],
                    }
                )
        else:
            replay_context.pop("field_context", None)
        replay_rag_config = (
            None
            if ctx.settings.allow_rag_config_override and payload.rag_config is None
            else ctx.runtime_rag_config(payload.rag_config)
        )
        replay_model_id = (
            None
            if ctx.settings.allow_model_id_override and payload.model_id is None
            else ctx.runtime_model_id(payload.model_id, mode=payload.mode)
        )
        try:
            output = await asyncio.to_thread(
                replay_turn,
                store=ctx.store,
                settings=ctx.settings,
                base_turn_id=payload.base_turn_id,
                override={
                    "session_id": "",
                    "mode": payload.mode,
                    "model_id": replay_model_id,
                    "rag_config": replay_rag_config,
                    "max_tokens": payload.max_tokens,
                    "trace_options": payload.trace_options.model_dump(),
                    "top_k": payload.top_k,
                    "pipeline": payload.pipeline,
                    "authorized_session_context": replay_context,
                },
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=404 if "not found" in str(exc) else 400,
                detail=str(exc),
            )
        return {
            "turn_id": output["turn_id"],
            "turn": output.get("turn"),
            "base_turn": output.get("base_turn"),
            "config_delta": output.get("config_delta", {}),
            "pipeline": payload.pipeline,
        }
