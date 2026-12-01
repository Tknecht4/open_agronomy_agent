"""Bounded release-suite execution with immutable inputs and append-only cells."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
import queue
import random
import re
import resource
import signal
import subprocess
import sys
import tempfile
import time
import threading
from pathlib import Path
from typing import Any, Mapping

import yaml

from agronomy_agent.release_evaluation import (
    DEFAULT_PROCESS_POLICY,
    ROOT,
    build_plan,
    bind_controller_inputs,
    checked_path,
    controlled_inputs,
    digest,
    environment_identity,
    file_digest,
    load_registry,
    plan_identity,
    source_identity,
    read_controller_inputs,
    read_stop_policy,
    bind_stop_policy,
    validate_parallel_slots,
    validate_process_policy,
    validate_task_exposure,
    validate_worker_runtime,
    planned_analysis_condition,
    worker_case,
    write_new_json,
)
from agronomy_agent.release_eval_analysis import compare, public_projection, summarize


class _PolicyStop(ValueError):
    def __init__(self, reason: str, detail: Any = None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def _capacity(directory: Path, policy: Mapping[str, Any], *, dispatch: bool = True) -> dict[str, Any]:
    allocated = 0
    for path in directory.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise _PolicyStop("invalid_retained_path")
        if path.is_file():
            info = path.stat()
            allocated += info.st_blocks * 512
            if info.st_size > policy["file_hardcap_bytes"]:
                raise _PolicyStop("file_hardcap", {"path": str(path), "bytes": info.st_size})
    free = os.statvfs(directory).f_bavail * os.statvfs(directory).f_frsize
    reserve = policy["finalization_reserve_bytes"] if dispatch else 0
    # Leave one maximum file of monitored overshoot headroom before dispatch.
    headroom = policy["file_hardcap_bytes"] if dispatch else 0
    snapshot = {"allocated_entry_bytes": allocated, "free_bytes": free}
    if allocated + reserve + headroom >= policy["retention_budget_bytes"]:
        raise _PolicyStop("retention_capacity", snapshot)
    if free < policy["minimum_free_bytes"] + reserve + headroom:
        raise _PolicyStop("free_capacity", snapshot)
    return snapshot


@contextmanager
def _owned_cancellation(enabled: bool):
    previous = {}
    requested = False
    def cancel(_signum, _frame):
        nonlocal requested
        if not requested:
            requested = True
            raise KeyboardInterrupt
    if enabled and threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, cancel)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


@contextmanager
def _cleanup_shield():
    """Repeated cancellation never interrupts containment of our owned group."""
    previous, pending = {}, []
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda number, _frame: pending.append(number))
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if pending:
            handler = previous[pending[0]]
            if callable(handler):
                handler(pending[0], None)
            elif handler != signal.SIG_IGN:
                raise KeyboardInterrupt


def _parent_write_guard(directory: Path, policy: Mapping[str, Any], *, extra: bytes,
                        path: Path, append: bool = False) -> None:
    if path.is_symlink():
        raise _PolicyStop("invalid_retained_path")
    size = (path.stat().st_size if append and path.exists() else 0) + len(extra)
    if size > policy["file_hardcap_bytes"]:
        raise _PolicyStop("parent_file_hardcap", str(path))
    current = _capacity(directory, policy, dispatch=False)
    charge = ((len(extra) + 4095) // 4096) * 4096
    if (current["allocated_entry_bytes"] + charge + policy["finalization_reserve_bytes"] > policy["retention_budget_bytes"]
            or current["free_bytes"] - charge < policy["minimum_free_bytes"] + policy["finalization_reserve_bytes"]):
        raise _PolicyStop("parent_write_capacity")


def _required_worker_identity(row: Mapping[str, Any], plan: Mapping[str, Any]) -> str:
    """Use original worker fields, never the planned outer-cell overlay, as proof."""
    try:
        if validate_worker_runtime(plan, row, row) != "verified_worker_config_bytes":
            raise _PolicyStop("required_worker_config_unknown")
        if row.get("runtime_input_binding_status", "verified_worker_config_bytes") != "verified_worker_config_bytes":
            raise _PolicyStop("required_worker_config_unknown")
        cell = next((item for item in plan["matrix"] if item["observation_id"] == row.get("observation_id")), None)
        is_alias = row.get("deduplication_role") == "projected_alias" and row.get("deduplicated_from_observation_id") is not None
        worker_cell = (
            next((item for item in plan["matrix"] if item["observation_id"] == row["deduplicated_from_observation_id"]), None)
            if is_alias
            else cell
        )
        observed = row.get("worker_input_binding")
        if cell is None or worker_cell is None or not isinstance(observed, Mapping):
            raise _PolicyStop("required_worker_identity_unknown")
        for key in ("observation_id", "case_id", "suite_id", "arm_id", "trial_id", "backend"):
            # The canonical executor does not emit the controller's observation/suite IDs.
            # Its case/arm/trial/backend and projected-case hash are mandatory evidence.
            if key in {"observation_id", "suite_id"} and observed.get(key) is None:
                continue
            if observed.get(key) is None:
                raise _PolicyStop("required_worker_identity_unknown", key)
            if observed[key] != worker_cell[key] or row.get(key) != cell[key]:
                raise _PolicyStop("worker_identity_drift", key)
        case = next(case for case in plan["cases"] if case["case_id"] == cell["case_id"] and case["suite_id"] == cell["suite_id"])
        worker_source_case = (
            next(c for c in plan["cases"] if c["case_id"] == worker_cell["case_id"] and c["suite_id"] == worker_cell["suite_id"])
            if is_alias
            else case
        )
        expected_case = digest(worker_case(worker_source_case)) if row.get("schema_version") == "open_agronomy_agent.release_product_cell.v1" else worker_cell["case_sha256"]
        if observed.get("case_sha256") is None:
            raise _PolicyStop("required_worker_identity_unknown", "case_sha256")
        if observed["case_sha256"] != expected_case or row.get("case_sha256") != cell["case_sha256"]:
            raise _PolicyStop("worker_identity_drift", "case_sha256")
        for key, expected in (("model_id", plan["model"]["id"]), ("model_revision", plan["model"]["revision"])):
            if observed.get(key) is not None and observed[key] != expected:
                raise _PolicyStop("model_identity_drift", key)
        if "controller_inputs" in plan:
            exposure = validate_task_exposure(case, cell["arm_id"], row.get("task_exposure"))
            if exposure["status"].startswith("unknown_missing") or exposure["status"] == "unknown_incomplete_exposure":
                raise _PolicyStop("required_task_exposure_unknown")
            if row.get("task_input_status") != exposure["status"] or row.get("task_input_sha256") != exposure["task_input_sha256"]:
                raise _PolicyStop("task_exposure_drift")
        return row["config_identity"]["model"]["sha256"]
    except _PolicyStop:
        raise
    except (ValueError, KeyError, TypeError, StopIteration) as exc:
        raise _PolicyStop("worker_identity_binding_invalid", str(exc)) from exc


def _editor_identity_unobserved(turn: Mapping[str, Any]) -> bool:
    """Current producer does not bind an independent identity to editor attempts."""
    metadata = turn.get("metadata") or {}
    if not isinstance(metadata, Mapping):
        return True
    if (turn.get("verification_observation") or {}).get("status") == "unknown_after_draft_return":
        return True
    if any(turn.get(key) is not None for key in ("editor_generation_stats", "verification_generation_stats")):
        return True
    for editor in (turn.get("editor"), metadata.get("answer_verification")):
        if editor is None:
            continue
        if not isinstance(editor, Mapping) or any(editor.get(key) is not None for key in ("generation_stats", "editor_output")):
            return True
        if editor.get("rewrite_accepted") is True or editor.get("triggered") is True or "editor_error" in (editor.get("rejection_reasons") or []):
            return True
    return False


def _identity_shapes(turn: Any) -> None:
    """Malformed optional mirrors are unknown, never erased by ``or {}``."""
    if not isinstance(turn, Mapping):
        raise _PolicyStop("required_identity_evidence_unknown")
    for record, keys in ((turn, ("metadata", "model_execution", "model_revision_observation", "verification_observation", "draft_checkpoint", "editor", "generation_stats", "model_identity", "editor_generation_stats", "verification_generation_stats", "editor_observation", "editor_model_identity", "editor_checkpoint")),
                         (turn.get("metadata") or {}, ("generation_bypass", "generation_stats", "model_identity", "answer_verification"))):
        if not isinstance(record, Mapping) or any(record.get(key) is not None and not isinstance(record[key], Mapping) for key in keys):
            raise _PolicyStop("required_identity_evidence_unknown")
    for editor in (turn.get("editor"), (turn.get("metadata") or {}).get("answer_verification")):
        if editor is not None and (not isinstance(editor.get("rejection_reasons", []), list)
                                   or editor.get("generation_stats") is not None and not isinstance(editor["generation_stats"], Mapping)
                                   or editor.get("editor_observation") is not None and not isinstance(editor["editor_observation"], Mapping)):
            raise _PolicyStop("required_identity_evidence_unknown")


def _verification_no_editor_evidence(turn: Mapping[str, Any], stage: Mapping[str, Any]) -> None:
    record = (turn.get("metadata") or {}).get("answer_verification")
    records = [item for item in (record, turn.get("editor")) if item is not None]
    if stage["state"] == "executed" or stage["evidence"]["executed"] is True:
        if (stage["state"] != "executed" or stage["evidence"]["executed"] is not True
                or not isinstance(record, Mapping)
                or record.get("triggered") is not False and (record.get("editor_observation") or {}).get("state") not in {"no_call", "returned"}):
            raise _PolicyStop("required_editor_identity_unknown")
    if any(digest(item) != stage["evidence"]["adjudication_sha256"] for item in records):
        raise _PolicyStop("contradictory_verification_evidence")


def _corroborated_no_model(turn: Mapping[str, Any]) -> bool:
    execution = turn.get("model_execution") or {}
    metadata = turn.get("metadata") or {}
    if execution.get("disposition") != "deterministic_bypass":
        return False
    from agronomy_agent.execution_core import validate_execution_stage_receipts
    try:
        stages = {item["stage_id"]: item for item in validate_execution_stage_receipts(turn.get("stage_receipts"))}
    except (ValueError, TypeError) as exc:
        raise _PolicyStop("required_no_model_evidence_unknown", str(exc)) from exc
    bypass, draft, verify, origin = (stages[key] for key in ("deterministic_bypass", "draft_generation", "verification", "fallback_origin"))
    _verification_no_editor_evidence(turn, verify)
    if not (turn.get("status") == "completed" and turn.get("execution_kind") == "production"
            and isinstance(metadata.get("generation_bypass"), Mapping) and bool(metadata["generation_bypass"])
            and not metadata.get("generation_fallback") and not metadata.get("generation_unavailable")
            and execution.get("synthetic") is False and execution.get("backend_available") is True
            and all(execution.get(key) is False for key in ("model_generation_eligible", "model_execution_eligible", "generation_stats_present"))
            and turn.get("model_execution_eligible") is False
            and (execution.get("generator_called") is None or execution["generator_called"] is False)
            and turn.get("generation_stats") is None and metadata.get("generation_stats") is None
            and not _editor_identity_unobserved(turn)
            and (turn.get("draft_checkpoint") or {}).get("status") == "not_observed"
            and bypass["state"] == "executed" and bypass["evidence"]["bypass_selected"] is True
            and draft["state"] == "bypassed" and draft["evidence"]["model_call_executed"] is False
            and draft["evidence"]["fallback_used"] is False
            and verify["state"] in {"not_applicable", "disabled_by_arm"} and verify["evidence"]["executed"] is False
            and origin["evidence"]["origin_class"] == "deterministic_bypass" and origin["evidence"]["fallback_used"] is False):
        raise _PolicyStop("contradictory_no_model_evidence")
    return True


def _bound_turn_identity(turn: Mapping[str, Any], plan: Mapping[str, Any], config_sha256: str, *, required: bool) -> None:
    execution = turn.get("model_execution") or {}
    identities = [value for value in (turn.get("model_identity"), (turn.get("metadata") or {}).get("model_identity"), execution.get("identity")) if value is not None]
    if not identities and not required:
        return
    if not identities or any(not isinstance(value, Mapping) for value in identities):
        raise _PolicyStop("required_model_identity_unknown")
    if any(digest(value) != digest(identities[0]) for value in identities[1:]):
        raise _PolicyStop("model_identity_drift", "conflicting identity mirrors")
    identity = identities[0]
    if identity.get("schema_version") != "open_agronomy_agent.model_identity_contract.v1":
        raise _PolicyStop("required_model_identity_unknown")
    for key, expected in (("configured_model_id", plan["model"]["id"]), ("configured_model_revision", plan["model"]["revision"]), ("model_config_sha256", config_sha256)):
        if identity.get(key) is None or expected is None:
            raise _PolicyStop("required_model_identity_unknown", key)
        if identity[key] != expected:
            raise _PolicyStop("model_identity_drift", key)
    runtime = identity.get("runtime")
    if runtime is not None or identity.get("status") == "verified_runtime_receipt":
        if not isinstance(runtime, Mapping) or any(runtime.get(key) is None for key in ("model_id", "model_revision")):
            raise _PolicyStop("required_model_identity_unknown", "runtime")
        if runtime["model_id"] != plan["model"]["id"] or runtime["model_revision"] != plan["model"]["revision"]:
            raise _PolicyStop("model_identity_drift", "runtime")


def _required_generation_identity(turn: Mapping[str, Any], plan: Mapping[str, Any], config_sha256: str) -> None:
    from agronomy_agent.release_eval_analysis import _verified_generation
    execution = turn.get("model_execution") or {}
    if (turn.get("execution_kind") not in {"production", "ungoverned_reference"}
            or execution.get("disposition") != "model_generated" or execution.get("backend_available") is not True
            or execution.get("generation_stats_present") is not True or turn.get("model_execution_eligible") is not True
            or execution.get("model_execution_eligible") is not True
            or "generator_called" in execution and execution["generator_called"] is not True):
        raise _PolicyStop("contradictory_model_execution")
    metadata = turn.get("metadata") or {}
    if metadata.get("generation_fallback") or metadata.get("generation_unavailable"):
        raise _PolicyStop("contradictory_model_execution", "backend fallback/unavailable")
    if metadata.get("generation_stats") is not None and digest(metadata["generation_stats"]) != digest(turn.get("generation_stats")):
        raise _PolicyStop("contradictory_model_execution", "generation stats mirrors")
    if turn.get("execution_kind") == "production":
        from agronomy_agent.execution_core import validate_execution_stage_receipts
        try:
            stages = {item["stage_id"]: item for item in validate_execution_stage_receipts(turn.get("stage_receipts"))}
            if (stages["draft_generation"]["state"] != "executed"
                    or stages["draft_generation"]["evidence"]["model_call_executed"] is not True
                    or stages["draft_generation"]["evidence"]["fallback_used"] is not False):
                raise ValueError("generated draft stage contradicts model execution")
        except (ValueError, TypeError) as exc:
            raise _PolicyStop("contradictory_model_execution", str(exc)) from exc
        _verification_no_editor_evidence(turn, stages["verification"])
        adjudication = metadata.get("answer_verification") or {}
        if adjudication.get("editor_observation") is not None:
            from agronomy_agent.execution_core import classify_verification_origin
            verification = stages["verification"]["evidence"]
            expected_origin = classify_verification_origin(adjudication,
                draft_sha256=verification["draft_sha256"], post_verification_sha256=verification["post_verification_sha256"])
            if any(stages["fallback_origin"]["evidence"].get(key) != value for key, value in expected_origin.items()):
                raise _PolicyStop("conflicting_verification_origin")
    _bound_turn_identity(turn, plan, config_sha256, required=True)
    if not _verified_generation(turn, plan["model"]["revision"]):
        raise _PolicyStop("required_model_identity_unknown")
    if _editor_identity_unobserved(turn) and not turn.get("editor_observation"):
        raise _PolicyStop("required_editor_identity_unknown")


def _required_editor_identity(turn: Mapping[str, Any], plan: Mapping[str, Any], row: Mapping[str, Any],
                              config_sha256: str, turn_index: int) -> None:
    """An editor owns its call evidence; it cannot borrow the draft identity."""
    from agronomy_agent.answer_verifier import validate_editor_observation
    observed = turn.get("editor_observation")
    records = [record for record in (turn.get("editor"), (turn.get("metadata") or {}).get("answer_verification")) if isinstance(record, Mapping)]
    if observed is None:
        if any(record.get("editor_observation") is not None for record in records):
            raise _PolicyStop("required_editor_identity_unknown")
        return
    try:
        observed = validate_editor_observation(observed)
    except (TypeError, ValueError) as exc:
        raise _PolicyStop("editor_observation_invalid", str(exc)) from exc
    checkpoint = turn.get("editor_checkpoint") or {}
    bindings = checkpoint.get("bindings") or {}
    if (not isinstance(bindings, Mapping) or not isinstance(bindings.get("source_files"), Mapping)
            or not isinstance(checkpoint.get("events"), list)
            or any(not isinstance(event, Mapping) or not isinstance(event.get("path"), str)
                   or not isinstance(event.get("sha256"), str) or len(event["sha256"]) != 64
                   for event in checkpoint["events"])):
        raise _PolicyStop("editor_checkpoint_binding_unknown")
    expected_case_id = (
        row["deduplicated_from_case_id"]
        if row.get("deduplication_role") == "projected_alias" and row.get("deduplicated_from_case_id")
        else row["case_id"]
    )
    if (checkpoint.get("status") != "retained" or not checkpoint.get("events")
            or checkpoint.get("observation_receipt_sha256") != observed["receipt_sha256"]
            or any(bindings.get(key) != value for key, value in (
                ("case_id", expected_case_id), ("case_sha256", row["worker_input_binding"]["case_sha256"]),
                ("arm_id", row["arm_id"]), ("trial_id", row["trial_id"]), ("turn_index", turn_index)))
            or bindings.get("config_identity") != row.get("config_identity")):
        raise _PolicyStop("editor_checkpoint_binding_unknown")
    sources = {"executor": "src/agronomy_agent/release_eval_executor.py",
               "service": "src/agronomy_agent/server/services/chat_service.py",
               "verifier": "src/agronomy_agent/answer_verifier.py"}
    if any(not plan.get("source", {}).get("files", {}).get(path)
           or (bindings.get("source_files") or {}).get(label) != plan["source"]["files"][path]
           for label, path in sources.items()):
        raise _PolicyStop("editor_checkpoint_source_unknown")
    for record in records:
        if record.get("editor_observation") is not None and record["editor_observation"] != observed:
            raise _PolicyStop("conflicting_editor_observation")
    if observed["state"] == "no_call":
        if any(turn.get(key) is not None for key in ("editor_generation_stats", "verification_generation_stats", "editor_model_identity")):
            raise _PolicyStop("contradictory_editor_no_call")
        if any(record.get("editor_output") is not None or record.get("generation_stats") is not None
               or record.get("rewrite_accepted") is True for record in records):
            raise _PolicyStop("contradictory_editor_no_call")
        return
    if observed["state"] != "returned" or observed.get("identity_status") not in {
        "observed_native_call",
        "observed_verified_call",
        "observed_llama_server_call",
    }:
        raise _PolicyStop("required_editor_identity_unknown")
    contract = (plan.get("editor_runtime_contracts") or {}).get(row["trial_id"])
    if (not isinstance(contract, Mapping) or contract.get("model_config_sha256") != config_sha256
            or any(type(contract.get(key)) is not int or contract[key] <= 0 for key in ("max_tokens", "context_limit_tokens"))
            or any(not isinstance(contract.get(key), str) or not contract[key] for key in ("model_id", "model_revision"))):
        raise _PolicyStop("required_editor_config_unknown")
    if (observed.get("stats_freshness") not in {"native_call_reset", "advanced_call_marker"}
            or any(not isinstance(observed.get(key), str) or len(observed[key]) != 64 for key in ("prompt_sha256", "raw_output_sha256", "normalized_output_sha256"))
            or type(observed.get("requested_max_tokens")) is not int or observed["requested_max_tokens"] <= 0):
        raise _PolicyStop("required_editor_identity_unknown")
    stats, identity, native = (observed.get(key) for key in ("generation_stats", "model_identity", "native_observation"))
    if not isinstance(stats, Mapping) or not isinstance(identity, Mapping):
        raise _PolicyStop("required_editor_identity_unknown")
    id_backend = identity.get("backend")
    id_status = identity.get("status")
    verified_pairs = {
        ("llama_server_local", "verified_managed_sidecar"),
        ("llama_server_local", "verified_runtime_receipt"),
        ("openai_compatible_http", "verified_runtime_receipt"),
        ("mlx_local", "verified_direct_loader"),
    }
    if (id_backend, id_status) not in verified_pairs:
        raise _PolicyStop("editor_model_identity_drift")
    if (
        stats.get("generation_lock_model_id") != contract["model_id"]
        or stats.get("generation_lock_model_revision") != contract["model_revision"]
    ):
        raise _PolicyStop("editor_model_identity_drift")
    if id_backend == "mlx_local":
        if not isinstance(native, Mapping):
            raise _PolicyStop("required_editor_identity_unknown")
        expected = {
            "model_id": contract["model_id"],
            "model_revision": contract["model_revision"],
            "snapshot_revision": contract["model_revision"],
        }
        if any(native.get(key) != value for key, value in expected.items()):
            raise _PolicyStop("editor_model_identity_drift")
        if not isinstance(native.get("snapshot_path_sha256"), str) or len(native["snapshot_path_sha256"]) != 64:
            raise _PolicyStop("required_editor_identity_unknown")
    else:
        runtime = identity.get("runtime") if isinstance(identity.get("runtime"), Mapping) else {}
        if (
            runtime.get("model_id") != contract["model_id"]
            or runtime.get("model_revision") != contract["model_revision"]
        ):
            raise _PolicyStop("editor_model_identity_drift")
        native_map = native if isinstance(native, Mapping) else {}
        gguf_sha = (
            runtime.get("gguf_sha256")
            or runtime.get("model_artifact_manifest_sha256")
            or native_map.get("gguf_sha256")
        )
        binary_sha = (
            runtime.get("binary_sha256")
            or runtime.get("server_command_sha256")
            or native_map.get("binary_sha256")
        )
        if (
            not isinstance(gguf_sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", gguf_sha)
            or not isinstance(binary_sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", binary_sha)
        ):
            raise _PolicyStop("required_editor_identity_unknown")
        if native_map:
            if (
                native_map.get("model_id") not in (None, contract["model_id"])
                or native_map.get("model_revision") not in (None, contract["model_revision"])
            ):
                raise _PolicyStop("editor_model_identity_drift")
    budget = observed.get("editor_context_budget") or {}
    runtime_ctx = (identity.get("runtime") or {}).get("context_size") if isinstance(identity.get("runtime"), Mapping) else None
    native_limit = (
        native.get("context_window_tokens") if isinstance(native, Mapping) else None
    ) or budget.get("context_window_tokens") or runtime_ctx
    if type(native_limit) is not int or native_limit <= 0:
        raise _PolicyStop("required_editor_context_unknown")
    expected_limit = min(contract["context_limit_tokens"], native_limit) if type(native_limit) is int and native_limit > 0 else contract["context_limit_tokens"]
    tokens = stats.get("generation_tokens")
    cached_tokens = stats.get("cached_prompt_tokens", 0)
    cached_zero = (
        cached_tokens is None
        or (type(cached_tokens) is int and cached_tokens == 0)
        or (isinstance(cached_tokens, float) and cached_tokens == 0.0)
    )
    if (observed["requested_max_tokens"] != contract["max_tokens"] or budget.get("reserved_output_tokens") != contract["max_tokens"]
            or budget.get("context_limit_tokens") != expected_limit or budget.get("status") != "within_budget"
            or budget.get("token_count_basis") != "tokenizer" or stats.get("prompt_cache_enabled") is not False
            or not cached_zero or stats.get("prompt_cache_hit") is True
            or isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or not math.isfinite(tokens)
            or not 0 <= tokens <= contract["max_tokens"]):
        raise _PolicyStop("editor_runtime_contract_drift")
    _bound_turn_identity({"model_identity": identity}, plan, config_sha256, required=True)
    if (turn.get("editor_model_identity") != identity or turn.get("editor_generation_stats") != stats
            or turn.get("verification_generation_stats") != stats or not records):
        raise _PolicyStop("conflicting_editor_observation")
    for record in records:
        if (record.get("editor_observation") != observed or record.get("model_identity") != identity
                or record.get("generation_stats") != stats or record.get("triggered") is not True
                or not isinstance(record.get("editor_output"), str)
                or digest(record["editor_output"]) != observed["normalized_output_sha256"]):
            raise _PolicyStop("conflicting_editor_observation")


def _editor_runtime_contract(config: Mapping[str, Any], config_sha256: str) -> dict[str, Any]:
    """Prospective contract derived from the same hash-bound effective worker YAML."""
    verification = config.get("answer_verification") or {}
    context = config.get("context_management") or {}
    model_id = verification.get("model_id") or config.get("serving_model_id") or config["model_id"]
    contract = {"model_config_sha256": config_sha256, "model_id": model_id,
                "model_revision": verification.get("model_revision") or config.get("model_revision"),
                "max_tokens": verification.get("max_tokens", 180),
                "context_limit_tokens": context.get("context_limit_tokens", 8192)}
    if any(type(contract[key]) is not int or contract[key] <= 0 for key in ("max_tokens", "context_limit_tokens")):
        raise ValueError("invalid frozen editor runtime contract")
    return contract


def _attempt_stop(row: Mapping[str, Any], plan: Mapping[str, Any], *, product: bool) -> None:
    if row.get("status") not in ({"completed"} if product else {"pass"}):
        raise _PolicyStop("attempt_status", row.get("status"))
    from agronomy_agent.final_evaluation import historical_numeric_diagnostic

    diagnostic = (
        historical_numeric_diagnostic(plan, row)
        if product and row.get("arm_id") == "production_full" else None
    )
    diagnostic_checks = diagnostic["check_ids"] if diagnostic is not None else ()
    if any(
        check.get("passed") is not True and check.get("id") not in diagnostic_checks
        for check in row.get("checks") or []
    ):
        raise _PolicyStop("failed_check")
    if not product:
        return
    from agronomy_agent.release_eval_executor import observation_termination
    from agronomy_agent.release_eval_model_metrics import termination_evidence
    from agronomy_agent.release_eval_reanalysis import _merge_termination
    policy = plan["bounded_stop_policy"]["policy"]
    turns = row.get("turns") or []
    if policy["require_model_identity"]:
        if not isinstance(turns, list):
            raise _PolicyStop("required_identity_evidence_unknown")
        for turn in turns:
            _identity_shapes(turn)
    recorded = termination_evidence(row)
    derived = observation_termination(turns) if turns else None
    actual = termination_evidence({"termination": derived})
    if recorded["truncated"] is not None and actual["truncated"] is not None and recorded["truncated"] != actual["truncated"]:
        raise _PolicyStop("contradictory_termination")
    merged = _merge_termination(row.get("termination"), derived)
    terminal = termination_evidence({**row, "termination": merged})
    if terminal["truncated"] is True:
        raise _PolicyStop("generation_truncated")
    if policy["require_termination"] and terminal["status"] == "unknown":
        raise _PolicyStop("required_termination_unknown")
    if policy["require_model_identity"]:
        config_sha256 = _required_worker_identity(row, plan)
        revision = plan["model"].get("revision")
        if not turns:
            raise _PolicyStop("required_model_identity_unknown")
        for turn_index, turn in enumerate(turns, 1):
            execution = turn.get("model_execution") or {}
            observed = turn.get("model_revision_observation") or {}
            if any(observed.get(key) not in (None, revision) for key in ("configured", "resolved")):
                raise _PolicyStop("model_identity_drift")
            _required_editor_identity(turn, plan, row, config_sha256, turn_index)
            if _corroborated_no_model(turn):
                _bound_turn_identity(turn, plan, config_sha256, required=False)
                continue
            if (turn.get("metadata") or {}).get("generation_bypass") or execution.get("generator_called") is False:
                raise _PolicyStop("required_no_model_evidence_unknown")
            _required_generation_identity(turn, plan, config_sha256)


def _instrument_controls() -> dict[str, Any]:
    from agronomy_agent.evals import (
        score_item,
        score_item_numeric,
        score_item_agribench_proxy,
    )

    case = {
        "reference_numeric": 120.0,
        "reference_unit": "L/ha",
        "unit_aliases": ["L ha-1"],
        "absolute_tolerance": 0.1,
    }
    checks = []
    for text, expected in (
        ("120 L/ha", 100.0),
        ("120 lb/ac", 0.0),
        ("120", 0.0),
        ("Do not use 120 L/ha.", 0.0),
        ("Use 120 L/ha and 240 L/ha.", 0.0),
    ):
        score = score_item_numeric(text, case)
        checks.append(
            {
                "id": f"numeric_control_{len(checks)}",
                "passed": score["score"] == expected,
                "detail": {"expected": expected, "observed": score["score"]},
            }
        )
    empty = {"required_patterns": [], "forbidden_patterns": [], "ask_for_patterns": []}
    for scorer in (score_item, score_item_agribench_proxy):
        result = scorer("", empty)
        checks.append(
            {
                "id": f"empty_contract_{scorer.__name__}",
                "passed": result.get("score") is None
                and result.get("proxy_valid") is False,
            }
        )
    return {
        "component": "instrument",
        "status": "pass" if all(row["passed"] for row in checks) else "blocked",
        "checks": checks,
        "metrics": {
            "controls": len(checks),
            "failed": sum(not row["passed"] for row in checks),
        },
    }


def _stop_owned_processes(
    child: subprocess.Popen, *, new_session: bool, grace: float = 5.0
) -> None:
    """A leader's exit does not establish that its process group has exited."""
    if not new_session and child.poll() is not None:
        return
    probe_error = None
    try:
        os.killpg(child.pid, signal.SIGTERM) if new_session else child.terminate()
    except ProcessLookupError:
        return
    except PermissionError as exc:
        # A native exit can race the first signal too. Observe the owned
        # group within the existing bound; denial itself never proves exit.
        probe_error = exc
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        child.poll()  # reap the leader, while continuing to observe its group
        try:
            if new_session:
                os.killpg(child.pid, 0)
                probe_error = None
            elif child.poll() is not None:
                return
        except ProcessLookupError:
            return
        except PermissionError as exc:
            # macOS can transiently deny a group probe while SIGTERM is
            # completing. Retry within the bound; denial never proves exit.
            probe_error = exc
        time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    try:
        os.killpg(child.pid, signal.SIGKILL) if new_session else child.kill()
    except ProcessLookupError:
        pass
    child.wait(timeout=5)
    if probe_error is not None:
        raise PermissionError(
            "owned process group remained unobservable at cleanup deadline"
        ) from probe_error


def _worker_environment(
    cwd: Path,
    *,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AGRONOMY_AGENT_", "AGRONOMY_LLM_", "AGRONOMY_EVAL_LLAMA_"))
    }
    environment["AGRONOMY_AGENT_RUNTIME_ROOT"] = str(cwd)
    environment["AGRONOMY_AGENT_MODEL_BACKEND"] = "llama_server"
    environment["AGRONOMY_AGENT_PRIVATE_KNOWLEDGE"] = "0"
    environment["HF_HUB_OFFLINE"] = "1"
    environment["HF_HUB_DISABLE_TELEMETRY"] = "1"
    environment.pop("AGRONOMY_AGENT_PRIVATE_KNOWLEDGE_MANIFEST", None)
    environment["PYTHONPATH"] = str(cwd / "src") + os.pathsep + str(cwd)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        for key, value in extra_env.items():
            if value is not None:
                environment[str(key)] = str(value)
    return environment


def _command(
    argv: list[str],
    *,
    cwd: Path,
    output: Path,
    timeout: float,
    new_session: bool = True,
    execution_guard: Mapping[str, Any] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[int, str]:
    """Kill the complete owned process group on timeout, preserving its log."""
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = _worker_environment(cwd, extra_env=extra_env)
    end = time.monotonic() + timeout
    if execution_guard:
        end = min(end, execution_guard["deadline_monotonic"])
        _capacity(Path(execution_guard["directory"]), execution_guard["policy"])
        if time.monotonic() >= end:
            raise _PolicyStop("dispatch_deadline")
    with output.open("x", encoding="utf-8") as handle:
        effective_file_cap = None
        if execution_guard:
            _capacity(Path(execution_guard["directory"]), execution_guard["policy"])
            if time.monotonic() >= end:
                raise _PolicyStop("dispatch_deadline")
            cap = execution_guard["policy"]["file_hardcap_bytes"]
            _, inherited = resource.getrlimit(resource.RLIMIT_FSIZE)
            effective_file_cap = cap if inherited == resource.RLIM_INFINITY else min(cap, inherited)
        def file_limit():
            resource.setrlimit(resource.RLIMIT_FSIZE, (effective_file_cap, effective_file_cap))
        child = None
        try:
            # Defer cancellation until creation/assignment is inside containment.
            with _cleanup_shield():
                child = subprocess.Popen(
                    argv, cwd=cwd, env=environment, stdout=handle,
                    stderr=subprocess.STDOUT, start_new_session=new_session,
                    **({"preexec_fn": file_limit} if execution_guard else {}),
                )
            if execution_guard:
                write_new_json(output.parent / "child-dispatch.json", {"pid": child.pid,
                    "started_monotonic_seconds": time.monotonic(), "deadline_monotonic_seconds": end,
                    "effective_file_hardcap_bytes": effective_file_cap})
            if execution_guard is None:
                return child.wait(timeout=timeout), "completed"
            while True:
                try:
                    _capacity(Path(execution_guard["directory"]), execution_guard["policy"])
                except _PolicyStop as stop:
                    return 125, stop.reason
                if time.monotonic() >= end:
                    return 124, "timeout"
                status = child.poll()
                if status is not None:
                    # Some runtimes accept a short write at RLIMIT_FSIZE and
                    # exit successfully. A log at the ceiling cannot establish
                    # complete output, even if no later write raised EFBIG.
                    if status == 0 and output.stat().st_size >= effective_file_cap:
                        return 125, "file_hardcap_reached"
                    return status, "completed"
                time.sleep(min(0.02, max(0, end - time.monotonic())))
        except subprocess.TimeoutExpired:
            return 124, "timeout"
        finally:
            # Success, timeout and owner cancellation all close the owned group.
            # Nested commands share that group; only their direct child is owned
            # here, and the outer worker owner contains any remaining descendants.
            if child is not None:
                with _cleanup_shield():
                    _stop_owned_processes(child, new_session=new_session)


def execute_worker(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Worker entry; product outputs retain all turns and local traces privately."""
    kind = spec["kind"]
    directory = Path(spec["directory"])
    if kind == "product":
        from agronomy_agent.release_eval_executor import execute_product_case
        factory_arguments = {}
        if spec["cell"]["backend"] == "codex_app_server":
            from agronomy_agent.release_eval_external import phase_factories
            draft, editor = phase_factories(spec["external_generation"],
                model_config=Path(spec["model_config"]), arm=spec["cell"]["arm_id"], max_tokens=spec["max_tokens"])
            factory_arguments = {"generation_backend_factory": draft, "verification_backend_factory": editor}
        return execute_product_case(
            spec["case"],
            model_config=Path(spec["model_config"]),
            rag_config=Path(spec["rag_config"]),
            arm_id=spec["cell"]["arm_id"],
            backend=spec["cell"]["backend"],
            max_tokens=spec["max_tokens"],
            output_dir=directory / "product",
            trial_id=spec["cell"]["trial_id"],
            process_policy=spec.get("process_policy", DEFAULT_PROCESS_POLICY),
            parallel_slots=spec.get("parallel_slots"),
            allow_mtp_in_eval=spec.get("allow_mtp_in_eval"),
            **factory_arguments,
        )
    if kind == "instrument":
        return _instrument_controls()
    if kind == "capability":
        from scripts.run_benchmark_capability_conformance import run_conformance

        result = run_conformance(
            ROOT / "configs/benchmark_capability_conformance_v5.json"
        )
        write_new_json(directory / "capability.json", result)
        return {
            "component": kind,
            "status": result["status"],
            "metrics": {
                "capabilities": len(result["capabilities"]),
                "operations": sum(
                    row["declared_operation_count"] for row in result["capabilities"]
                ),
                "failures": len(result["failures"]),
            },
        }
    if kind == "retrieval":
        from scripts.evaluate_offline_corpus_retrieval import evaluate

        minimum = {
            key.removeprefix("minimum_"): value
            for key, value in spec["registry"]["retrieval_policy"].items()
        }
        result = evaluate(
            config_path=Path(spec["rag_config"]),
            case_path=ROOT / "data/eval/offline_corpus_retrieval.jsonl",
            suite_path=ROOT / "data/manifests/offline_corpus_retrieval_suite.json",
            threshold_policy={"minimum_rates": minimum},
        )
        write_new_json(directory / "retrieval.json", result)
        status, _ = _command(
            [sys.executable, str(ROOT / "scripts/audit_runtime_corpus.py")],
            cwd=ROOT,
            output=directory / "corpus-audit.log",
            timeout=spec["timeout"],
            new_session=False,
        )
        metrics = {
            "positive_cases": result["positive_case_count"],
            "negative_cases": result["negative_case_count"],
            "blocked_cases": result["blocked_case_count"],
            "failed_cases": result["failed_case_count"],
            "positive_recall_at_7": result["summary"]["recall_at_7"]["mean"],
            "positive_ndcg_at_7": result["summary"]["ndcg_at_7"]["mean"],
            "negative_control_compliance": result["summary"][
                "negative_control_compliance_rate"
            ]["mean"],
            "source_locator_validity": result["summary"][
                "source_locator_validity_rate"
            ]["mean"],
            "authority_compliance": result["summary"][
                "jurisdiction_authority_compliance_rate"
            ]["mean"],
        }
        if "final_inventory" in spec["registry"]:
            metrics.update(
                cases=result["executed_case_count"],
                blocked_case_ids=sorted(
                    row["case_id"] for row in result["results"]
                    if row["execution_status"] == "blocked"
                ),
            )
        return {
            "component": kind,
            "status": (
                "pass"
                if result["evaluation_gate"]["passed"] and status == 0
                else "blocked"
            ),
            "metrics": metrics,
            "checks": [
                {"id": "runtime_corpus_audit", "passed": status == 0},
                {
                    "id": "retrieval_gate",
                    "passed": result["evaluation_gate"]["passed"],
                    "detail": result["evaluation_gate"],
                },
            ],
        }
    if kind == "field_data":
        from agronomy_agent.field_data_benchmark import run_pilot

        result = run_pilot(
            ROOT / "data/eval/field_data_pilot_v1", directory / "field-data"
        )
        return {
            "component": kind,
            "status": (
                "pass"
                if result["failed_case_count"] == 0 and result["runtime_code_stable"]
                else "blocked"
            ),
            "metrics": {
                "cases": result["case_count"],
                "failed": result["failed_case_count"],
                "product_mode": result["product_mode"],
                "dependent_bundle_counts": result["source_group_bundle_counts"],
            },
        }
    if kind == "product_contracts":
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            *spec["registry"]["product_contract_tests"],
        ]
        status, disposition = _command(
            command,
            cwd=ROOT,
            output=directory / "contracts.log",
            timeout=spec["timeout"],
            new_session=False,
        )
        return {
            "component": kind,
            "status": "pass" if status == 0 else "blocked",
            "metrics": {
                "test_files": len(spec["registry"]["product_contract_tests"]),
                "exit_code": status,
                "disposition": disposition,
            },
        }
    if kind == "performance":
        command = [
            sys.executable,
            str(ROOT / "scripts/profile_workspace_backend.py"),
            "--output-dir",
            str(directory / "backend-profile"),
            "--warm-repeats",
            str(spec["registry"]["profiles"][spec["profile"]]["performance_repeats"]),
        ]
        status, disposition = _command(
            command,
            cwd=ROOT,
            output=directory / "performance.log",
            timeout=spec["timeout"],
            new_session=False,
        )
        receipt = directory / "backend-profile/receipt.json"
        result = json.loads(receipt.read_text()) if receipt.is_file() else {}
        cells = result.get("cells") or {}
        repeats = spec["registry"]["profiles"][spec["profile"]]["performance_repeats"]
        expected_cells = spec["registry"]["backend_performance_policy"][
            "required_warm_cells"
        ]
        completed_cells = all(
            name in cells
            and cells[name].get("status") == "completed"
            and cells[name].get("requested_samples") == repeats
            and cells[name].get("timing", {}).get("samples") == repeats
            and isinstance(cells[name].get("timing", {}).get("p95_ms"), (int, float))
            and not isinstance(cells[name]["timing"]["p95_ms"], bool)
            and math.isfinite(cells[name]["timing"]["p95_ms"])
            and cells[name]["timing"]["p95_ms"] >= 0
            for name in expected_cells
        )
        return {
            "component": kind,
            "status": (
                "pass"
                if status == 0
                and result.get("status") == "completed"
                and completed_cells
                else "blocked"
            ),
            "checks": [
                {
                    "id": "backend_profile_cell_coverage",
                    "passed": completed_cells,
                    "detail": {
                        "required_cells": expected_cells,
                        "requested_samples": repeats,
                    },
                }
            ],
            "metrics": {
                "boundary": "synthetic_mock_backend_and_storage_only",
                "exit_code": status,
                "disposition": disposition,
                "repeats": spec["registry"]["profiles"][spec["profile"]][
                    "performance_repeats"
                ],
                "cells": {
                    name: {
                        key: value
                        for key, value in cell.items()
                        if key in {"status", "timing", "requested_samples"}
                    }
                    for name, cell in cells.items()
                },
            },
        }
    raise ValueError(f"unknown release component: {kind}")


def _subprocess_cell(
    spec: dict[str, Any],
    *,
    timeout: float,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    directory = Path(spec["directory"])
    if directory.exists():
        # No automatic rerun after an interrupted child: that would select an
        # eventual successful sample and erase the original attempt.
        return {
            "status": "failed",
            "error_type": "InterruptedAttempt",
            "checks": [
                {
                    "id": "fresh_cell_directory",
                    "passed": False,
                    "detail": "interrupted cell artifacts retained; start a successor run to retry",
                }
            ],
        }
    directory.mkdir(parents=True)
    if spec.get("execution_guard"):
        guard = spec["execution_guard"]
        _parent_write_guard(Path(guard["directory"]), guard["policy"], path=directory / "spec.json",
            extra=(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())
    write_new_json(directory / "spec.json", spec)
    result_path = directory / "worker-result.json"
    try:
        status, disposition = _command(
        [
            sys.executable,
            str(ROOT / "scripts/run_release_evaluation.py"),
            "--worker-spec",
            str(directory / "spec.json"),
            "--worker-output",
            str(result_path),
        ],
        cwd=ROOT,
        output=directory / "execution.log",
        timeout=timeout,
        execution_guard=spec.get("execution_guard"),
        extra_env=extra_env,
        )
    except KeyboardInterrupt:
        if not spec.get("execution_guard"):
            raise
        status, disposition = 130, "owner_cancelled"
    result = (
        json.loads(result_path.read_text())
        if result_path.is_file()
        else {"status": "failed", "checks": []}
    )
    if status != 0:
        result["status"] = "failed"
        result.setdefault("checks", []).append(
            {
                "id": "child_completion",
                "passed": False,
                "detail": {"exit_code": status, "disposition": disposition},
            }
        )
    result["worker_exit_code"] = status
    if status != 0:
        result["worker_disposition"] = disposition
    return result


class _PersistentWorkerHandle:
    """One owned long-lived product-cell worker subprocess communicating over JSONL pipes."""

    def __init__(
        self,
        *,
        key: tuple[str, str],
        backend: str,
        process: subprocess.Popen[str],
        log_handle: Any,
        log_path: Path,
        effective_file_cap: int | None,
    ) -> None:
        self.key = key
        self.backend = backend
        self.process = process
        self.log_handle = log_handle
        self.log_path = log_path
        self.effective_file_cap = effective_file_cap
        self.line_queue: queue.Queue[str | None] = queue.Queue()
        self._closed = False
        self._reader = threading.Thread(
            target=self._read_stdout,
            name=f"eval-worker-reader-{backend}-{process.pid}",
            daemon=True,
        )
        self._reader.start()

    def _read_stdout(self) -> None:
        stdout = self.process.stdout
        try:
            if stdout is None:
                return
            while True:
                line = stdout.readline()
                if not line:
                    break
                self.line_queue.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self.line_queue.put(None)

    def alive(self) -> bool:
        return not self._closed and self.process.poll() is None

    def close(self, *, graceful: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        with _cleanup_shield():
            if graceful and self.process.poll() is None and self.process.stdin is not None:
                try:
                    self.process.stdin.write(
                        json.dumps({"cmd": "shutdown"}, ensure_ascii=False) + "\n"
                    )
                    self.process.stdin.flush()
                    self.process.stdin.close()
                    self.process.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            # Terminate owned process group BEFORE closing stdout so the reader
            # thread blocked in stdout.readline() receives EOF instead of
            # deadlocking on the TextIOWrapper lock while the child sleeps.
            _stop_owned_processes(self.process, new_session=True)
            self._reader.join(timeout=1.0)
            for stream in (self.process.stdin, self.process.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                self.log_handle.flush()
            except OSError:
                pass
            try:
                self.log_handle.close()
            except OSError:
                pass


class _PersistentWorkerPool:
    """Manage reusable product-cell worker subprocesses with strict isolation & fault respawn."""

    def __init__(
        self,
        output_dir: Path,
        *,
        cwd: Path = ROOT,
        worker_argv: list[str] | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        self._output_dir = output_dir
        self._cwd = cwd
        self._extra_env = dict(extra_env or {})
        self._worker_argv = list(
            worker_argv
            if worker_argv is not None
            else [
                sys.executable,
                "-m",
                "agronomy_agent.release_eval_executor",
                "--worker-loop",
            ]
        )
        self._pool_lock = threading.Lock()
        self._workers: dict[str, _PersistentWorkerHandle] = {}
        self._idle_workers: dict[str, list[_PersistentWorkerHandle]] = {}
        self._active_workers: set[_PersistentWorkerHandle] = set()
        self._spawn_count = 0

    def _next_log_path(self, backend: str) -> Path:
        workers_dir = self._output_dir / "workers"
        workers_dir.mkdir(parents=True, exist_ok=True)
        with self._pool_lock:
            while True:
                self._spawn_count += 1
                candidate = workers_dir / f"worker-{backend}-{self._spawn_count:03d}.log"
                if not candidate.exists():
                    return candidate

    def _retire(self, backend: str, *, graceful: bool, handle: _PersistentWorkerHandle | None = None) -> None:
        if handle is None:
            with self._pool_lock:
                handle = self._workers.pop(backend, None)
        else:
            with self._pool_lock:
                if self._workers.get(backend) is handle:
                    self._workers.pop(backend, None)
                self._active_workers.discard(handle)
        if handle is not None:
            handle.close(graceful=graceful)

    def _spawn(
        self,
        *,
        backend: str,
        key: tuple[str, str],
        execution_guard: Mapping[str, Any] | None,
        extra_env: Mapping[str, str] | None = None,
    ) -> _PersistentWorkerHandle:
        log_path = self._next_log_path(backend)
        effective_file_cap = None
        if execution_guard:
            _capacity(Path(execution_guard["directory"]), execution_guard["policy"])
            cap = execution_guard["policy"]["file_hardcap_bytes"]
            _, inherited = resource.getrlimit(resource.RLIMIT_FSIZE)
            effective_file_cap = (
                cap if inherited == resource.RLIM_INFINITY else min(cap, inherited)
            )

        def _file_limit() -> None:
            resource.setrlimit(
                resource.RLIMIT_FSIZE, (effective_file_cap, effective_file_cap)
            )

        merged_env = {**self._extra_env, **(dict(extra_env) if extra_env else {})}
        log_handle = log_path.open("x", encoding="utf-8")
        try:
            with _cleanup_shield():
                child = subprocess.Popen(
                    self._worker_argv,
                    cwd=self._cwd,
                    env=_worker_environment(self._cwd, extra_env=merged_env or None),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log_handle,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                    **({"preexec_fn": _file_limit} if execution_guard else {}),
                )
        except BaseException:
            try:
                log_handle.close()
            except OSError:
                pass
            raise
        handle = _PersistentWorkerHandle(
            key=key,
            backend=backend,
            process=child,
            log_handle=log_handle,
            log_path=log_path,
            effective_file_cap=effective_file_cap,
        )
        with self._pool_lock:
            self._workers[backend] = handle
            self._active_workers.add(handle)
        return handle

    def _get_or_spawn(
        self,
        *,
        backend: str,
        key: tuple[str, str],
        execution_guard: Mapping[str, Any] | None,
        extra_env: Mapping[str, str] | None = None,
    ) -> _PersistentWorkerHandle:
        stale: list[_PersistentWorkerHandle] = []
        with self._pool_lock:
            idle = self._idle_workers.get(backend, [])
            while idle:
                candidate = idle.pop()
                if candidate.key == key and candidate.alive():
                    self._active_workers.add(candidate)
                    return candidate
                stale.append(candidate)
        for dead in stale:
            dead.close(graceful=True)
        return self._spawn(
            backend=backend,
            key=key,
            execution_guard=execution_guard,
            extra_env=extra_env,
        )

    def _release(self, backend: str, handle: _PersistentWorkerHandle, *, recycle: bool, graceful: bool) -> None:
        if recycle or not handle.alive():
            self._retire(backend, graceful=graceful, handle=handle)
            return
        with self._pool_lock:
            self._active_workers.discard(handle)
            self._idle_workers.setdefault(backend, []).append(handle)
            self._workers[backend] = handle

    def execute(
        self,
        spec: dict[str, Any],
        *,
        timeout: float,
        extra_env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        directory = Path(spec["directory"])
        if directory.exists():
            return {
                "status": "failed",
                "error_type": "InterruptedAttempt",
                "checks": [
                    {
                        "id": "fresh_cell_directory",
                        "passed": False,
                        "detail": "interrupted cell artifacts retained; start a successor run to retry",
                    }
                ],
            }
        directory.mkdir(parents=True)
        execution_guard = spec.get("execution_guard")
        if execution_guard:
            _parent_write_guard(
                Path(execution_guard["directory"]),
                execution_guard["policy"],
                path=directory / "spec.json",
                extra=(
                    json.dumps(
                        spec,
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                        allow_nan=False,
                    )
                    + "\n"
                ).encode(),
            )
        write_new_json(directory / "spec.json", spec)
        end = time.monotonic() + timeout
        if execution_guard:
            end = min(end, execution_guard["deadline_monotonic"])
            _capacity(Path(execution_guard["directory"]), execution_guard["policy"])
            if time.monotonic() >= end:
                raise _PolicyStop("dispatch_deadline")

        backend = str(spec["cell"]["backend"])
        key = (str(spec["model_config"]), str(spec["rag_config"]))
        obs_id = str(spec["cell"]["observation_id"])
        wire_spec = {k: v for k, v in spec.items() if k != "execution_guard"}
        payload = (
            json.dumps(
                {"request_id": obs_id, "spec": wire_spec},
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
        )

        handle = self._get_or_spawn(
            backend=backend, key=key, execution_guard=execution_guard, extra_env=extra_env
        )
        # If an idle worker died before accepting this request, respawn cleanly once.
        try:
            assert handle.process.stdin is not None
            handle.process.stdin.write(payload)
            handle.process.stdin.flush()
        except OSError:
            self._retire(backend, graceful=False, handle=handle)
            handle = self._spawn(
                backend=backend, key=key, execution_guard=execution_guard, extra_env=extra_env
            )
            try:
                assert handle.process.stdin is not None
                handle.process.stdin.write(payload)
                handle.process.stdin.flush()
            except OSError as exc:
                self._retire(backend, graceful=False, handle=handle)
                return {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "checks": [
                        {
                            "id": "child_completion",
                            "passed": False,
                            "detail": {
                                "exit_code": 1,
                                "disposition": "worker_write_failed",
                            },
                        }
                    ],
                    "worker_exit_code": 1,
                    "worker_disposition": "worker_write_failed",
                }

        if execution_guard:
            write_new_json(
                directory / "child-dispatch.json",
                {
                    "pid": handle.process.pid,
                    "process_policy": "persistent_worker",
                    "started_monotonic_seconds": time.monotonic(),
                    "deadline_monotonic_seconds": end,
                    "effective_file_hardcap_bytes": handle.effective_file_cap,
                },
            )

        status = 1
        disposition = "worker_exited"
        result: dict[str, Any] | None = None
        should_recycle = False
        try:
            while True:
                if execution_guard:
                    try:
                        _capacity(
                            Path(execution_guard["directory"]),
                            execution_guard["policy"],
                        )
                    except _PolicyStop as stop:
                        status, disposition = 125, stop.reason
                        should_recycle = True
                        break
                remaining = end - time.monotonic()
                if remaining <= 0:
                    status, disposition = 124, "timeout"
                    should_recycle = True
                    break
                try:
                    line = handle.line_queue.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if line is None:
                    exit_rc = handle.process.poll()
                    status = exit_rc if exit_rc not in (None, 0) else 1
                    disposition = "worker_exited"
                    should_recycle = True
                    break
                try:
                    response = json.loads(line)
                except json.JSONDecodeError:
                    status, disposition = 1, "worker_protocol_error"
                    should_recycle = True
                    break
                if (
                    not isinstance(response, Mapping)
                    or response.get("request_id") != obs_id
                    or not isinstance(response.get("result"), dict)
                ):
                    status, disposition = 1, "worker_protocol_mismatch"
                    should_recycle = True
                    break
                status = int(response.get("exit_code", 1))
                disposition = "completed"
                result = response["result"]
                if (
                    execution_guard
                    and status == 0
                    and handle.effective_file_cap is not None
                    and handle.log_path.is_file()
                    and handle.log_path.stat().st_size >= handle.effective_file_cap
                ):
                    status, disposition = 125, "file_hardcap_reached"
                    should_recycle = True
                if status != 0 or spec["case"].get("synthetic_fault"):
                    should_recycle = True
                break
        except KeyboardInterrupt:
            should_recycle = True
            self._release(backend, handle, recycle=True, graceful=False)
            if not execution_guard:
                raise
            status, disposition = 130, "owner_cancelled"
        else:
            self._release(
                backend,
                handle,
                recycle=should_recycle,
                graceful=(disposition == "completed"),
            )

        result_path = directory / "worker-result.json"
        if result is None:
            result = (
                json.loads(result_path.read_text(encoding="utf-8"))
                if result_path.is_file()
                else {"status": "failed", "checks": []}
            )
        if status != 0:
            result["status"] = "failed"
            result.setdefault("checks", []).append(
                {
                    "id": "child_completion",
                    "passed": False,
                    "detail": {"exit_code": status, "disposition": disposition},
                }
            )
        result["worker_exit_code"] = status
        if status != 0:
            result["worker_disposition"] = disposition
        return result

    def close(self) -> None:
        with self._pool_lock:
            all_handles = list(self._active_workers)
            for idle_list in self._idle_workers.values():
                all_handles.extend(idle_list)
            self._active_workers.clear()
            self._idle_workers.clear()
            self._workers.clear()
        seen: set[int] = set()
        for handle in all_handles:
            if id(handle) not in seen:
                seen.add(id(handle))
                handle.close(graceful=True)


def _append(path: Path, record: Mapping[str, Any], *, guard: Mapping[str, Any] | None = None) -> None:
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
    if guard:
        _parent_write_guard(Path(guard["directory"]), guard["policy"], path=path, extra=raw.encode(), append=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _ledger(path: Path, *, plan_sha256: str) -> list[dict[str, Any]]:
    rows = (
        [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        if path.is_file()
        else []
    )
    keys = []
    for row in rows:
        if row.get("plan_sha256") != plan_sha256 or row.get("record_sha256") != digest(
            {key: value for key, value in row.items() if key != "record_sha256"}
        ):
            raise ValueError("ledger source binding or record hash mismatch")
        for name, binding in (row.get("retained_artifacts") or {}).items():
            target = (path.parent / name).resolve()
            if (
                not target.is_relative_to(path.parent.resolve())
                or not target.is_file()
                or target.is_symlink()
                or file_digest(target) != binding["sha256"]
                or target.stat().st_size != binding["bytes"]
            ):
                raise ValueError("ledger retained artifact hash mismatch")
        keys.append(row.get("observation_id") or row.get("component"))
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate ledger identities")
    return rows


def _seal_record(record: dict[str, Any], plan_sha256: str) -> dict[str, Any]:
    record["plan_sha256"] = plan_sha256
    record["record_sha256"] = digest(record)
    return record


def retention_manifest(directory: Path) -> dict[str, Any]:
    files = {}
    excluded = {".run.lock", "retention.json"}
    if ((directory / "plan.json").is_file() and
            "bounded_stop_policy" in json.loads((directory / "plan.json").read_text())):
        # These closeout records bind the finalized retention seal and report,
        # and are independently validated by the retained-report reader.
        excluded.update({"closeout.json", "closeout-failure.json", "terminal-closeout.json"})
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("retained evaluation outputs must not contain symlinks")
        if path.is_file() and path.relative_to(directory).as_posix() not in excluded:
            files[path.relative_to(directory).as_posix()] = {
                "sha256": file_digest(path),
                "bytes": path.stat().st_size,
            }
        elif not path.is_dir() and not path.is_file():
            raise ValueError("retained evaluation output is not a regular file")
    return {
        "schema_version": "open_agronomy_agent.release_evaluation_retention.v1",
        "files": files,
        "files_sha256": digest(files),
        "total_bytes": sum(record["bytes"] for record in files.values()),
    }


def verify_retention(directory: Path) -> None:
    expected = json.loads((directory / "retention.json").read_text())
    if expected != retention_manifest(directory):
        raise ValueError("completed-run retained evidence hash mismatch")


def load_retained_report(path: Path) -> dict[str, Any]:
    """References are complete retained runs, not unattested aggregate JSON."""
    return _load_retained_report(path, terminal_seal_required=True)


def _load_retained_report(path: Path, *, terminal_seal_required: bool) -> dict[str, Any]:
    """The runner may inspect a provisional closeout under its held run lock."""
    path = path.resolve()
    directory = path if path.is_dir() else path.parent
    report_path = directory / "report.json"
    if not path.is_dir() and path != report_path:
        raise ValueError("reference must be a retained run or its report.json")
    verify_retention(directory)
    if not (directory / "plan.json").is_file():
        from agronomy_agent.release_eval_reanalysis import load_reference_report

        return load_reference_report(path)
    report = json.loads(report_path.read_text())
    plan = json.loads((directory / "plan.json").read_text())
    if report.get("plan_sha256") != plan_identity(plan):
        raise ValueError("reference plan/report binding differs")
    _ledger(directory / "observations.jsonl", plan_sha256=plan_identity(plan))
    _ledger(directory / "components.jsonl", plan_sha256=plan_identity(plan))
    if "bounded_stop_policy" in plan:
        closed = directory / "closeout.json"
        if not closed.is_file() or closed.is_symlink():
            raise ValueError("bounded terminal report has no verified closeout receipt")
        binding = {"plan_sha256": plan_identity(plan), "policy_sha256": plan["bounded_stop_policy"]["sha256"],
                   "report_sha256": file_digest(report_path), "retention_sha256": file_digest(directory / "retention.json"),
                   "clock_sha256": file_digest(directory / "run-clock.json")}
        receipt = json.loads(closed.read_text())
        if (receipt.get("record_sha256") != digest({k: v for k, v in receipt.items() if k != "record_sha256"})
                or any(receipt.get(k) != v for k, v in binding.items())
                or receipt.get("schema_version") != "open_agronomy_agent.bounded_closeout.v1"
                or type(receipt.get("observed_remaining_seconds")) not in (int, float)
                or not math.isfinite(receipt["observed_remaining_seconds"])
                or receipt.get("status") != ("complete_within_deadline" if receipt["observed_remaining_seconds"] >= 0 else "late_blocked")
                or file_digest(directory / "stop-policy.private.json") != binding["policy_sha256"]):
            raise ValueError("bounded closeout binding differs")
        late = receipt["status"] == "late_blocked"
        failure = directory / "closeout-failure.json"
        if failure.exists():
            failed = json.loads(failure.read_text())
            if failure.is_symlink() or failed.get("record_sha256") != digest({k: v for k, v in failed.items() if k != "record_sha256"}) or failed.get("closeout_sha256") != file_digest(closed):
                raise ValueError("bounded closeout failure binding differs")
            late = True
        terminal = None
        if terminal_seal_required:
            seal = directory / "terminal-closeout.json"
            if not seal.is_file() or seal.is_symlink():
                raise ValueError("bounded terminal disposition seal is missing")
            terminal = json.loads(seal.read_text())
            failure_sha256 = file_digest(failure) if failure.is_file() else None
            remaining = terminal.get("observed_remaining_seconds")
            if (terminal.get("schema_version") != "open_agronomy_agent.terminal_closeout.v1"
                    or terminal.get("record_sha256") != digest({k: v for k, v in terminal.items() if k != "record_sha256"})
                    or any(terminal.get(k) != v for k, v in binding.items())
                    or terminal.get("closeout_sha256") != file_digest(closed)
                    or terminal.get("failure_sha256") != failure_sha256
                    or type(remaining) not in (int, float) or not math.isfinite(remaining)
                    or terminal.get("status") != ("late_blocked" if late or remaining < 0 else "complete_within_deadline")):
                raise ValueError("required terminal disposition or failure presence differs")
            late = terminal["status"] == "late_blocked"
        execution = report["bounded_execution"]
        execution["closeout"] = receipt
        execution["closeout_receipt_sha256"] = file_digest(closed)
        execution["closeout_status"] = "late_blocked" if late else "complete_within_deadline"
        if terminal is not None:
            execution["terminal_seal"] = terminal
            execution["terminal_seal_sha256"] = file_digest(directory / "terminal-closeout.json")
        if late:
            execution["status"] = "terminal_stopped"
            execution["stop"] = execution.get("stop") or {"reason": "finalization_deadline", "detail": None}
            report["status"] = "blocked"
            report["failures"]["bounded_execution_stop"] = execution["stop"]
        elif execution["status"] == "awaiting_closeout":
            execution["status"] = "dispatch_complete"
    elif any((directory / name).exists() for name in ("closeout.json", "closeout-failure.json", "terminal-closeout.json")):
        raise ValueError("legacy run has unexpected bounded closeout files")
    return report


def _bind_artifacts(result: dict[str, Any], directory: Path, output_dir: Path) -> None:
    if directory.exists():
        retained = retention_manifest(directory)["files"]
        prefix = directory.relative_to(output_dir).as_posix()
        result["retained_artifacts"] = {
            prefix + "/" + name: value for name, value in retained.items()
        }


def _effective_yaml(path: Path, value: Mapping[str, Any]) -> None:
    expected = yaml.safe_dump(dict(value), sort_keys=True)
    if path.exists():
        if path.is_symlink() or path.read_text() != expected:
            raise ValueError("effective runtime config differs from frozen plan")
    else:
        with path.open("x") as handle:
            handle.write(expected)


def _bounded_clock(path: Path, *, plan_sha256: str, policy_sha256: str,
                   budget: float, entry_unix: float, resume: bool) -> dict[str, Any]:
    if not path.exists():
        if resume:
            raise ValueError("bounded resume requires the original durable run clock")
        clock = {"schema_version": "open_agronomy_agent.bounded_run_clock.v1",
                 "started_unix_seconds": entry_unix, "deadline_unix_seconds": entry_unix + budget,
                 "budget_seconds": budget, "plan_sha256": plan_sha256, "policy_sha256": policy_sha256}
        clock["record_sha256"] = digest(clock)
        write_new_json(path, clock)
    clock = json.loads(path.read_text())
    if path.is_symlink() or clock.get("record_sha256") != digest({k: v for k, v in clock.items() if k != "record_sha256"}):
        raise ValueError("bounded run clock integrity differs")
    if (clock.get("schema_version") != "open_agronomy_agent.bounded_run_clock.v1"
            or clock.get("plan_sha256") != plan_sha256 or clock.get("policy_sha256") != policy_sha256
            or clock.get("budget_seconds") != budget):
        raise ValueError("bounded run clock identity differs")
    for key in ("started_unix_seconds", "deadline_unix_seconds"):
        if type(clock.get(key)) not in (int, float) or not math.isfinite(clock[key]):
            raise ValueError("bounded run clock time is invalid")
    if clock["deadline_unix_seconds"] != clock["started_unix_seconds"] + budget or entry_unix < clock["started_unix_seconds"]:
        raise ValueError("bounded run clock deadline or wall-clock rollback")
    return clock


def resolve_model_config_override(
    model_config_path: Path | None, *, root: Path = ROOT
) -> str | None:
    """Validate an optional model config override and return its repo-relative path."""
    if model_config_path is None:
        return None
    raw_path = Path(model_config_path)
    resolved_root = root.resolve()
    if raw_path.is_absolute():
        resolved = raw_path.resolve()
        if not resolved.is_relative_to(resolved_root):
            raise ValueError(f"model_config override must reside inside the repository: {model_config_path}")
        rel = resolved.relative_to(resolved_root).as_posix()
    else:
        rel = raw_path.as_posix()
    checked_path(root, rel)
    return rel


def load_effective_registry(
    registry_path: Path,
    *,
    model_config_path: Path | None = None,
    root: Path = ROOT,
) -> dict[str, Any]:
    """Load the registry and optionally override model_config without mutating disk files."""
    registry = load_registry(registry_path, root=root)
    override = resolve_model_config_override(model_config_path, root=root)
    if override is not None:
        registry = {**registry, "model_config": override}
    return registry


def _write_llama_server_identity_receipts(
    *,
    runtime_identity: Mapping[str, Any],
    effective_dir: Path,
    trials: int,
    model_id: str,
    model_revision: str | None,
    receipt_dir: Path,
) -> dict[str, Path]:
    """Write per-trial verified runtime identity receipts in an ephemeral directory."""
    receipt_paths: dict[str, Path] = {}
    created_at = datetime.now(timezone.utc).isoformat()
    gguf_sha = runtime_identity.get("gguf_sha256")
    file_count = (
        1
        + (1 if runtime_identity.get("mmproj_sha256") else 0)
        + (1 if runtime_identity.get("mtp_draft_sha256") else 0)
    )
    for trial in range(1, trials + 1):
        trial_id = f"trial-{trial:03d}"
        effective_model_path = effective_dir / f"model-{trial_id}.yaml"
        payload = {
            "schema_version": "open_agronomy_agent.model_host_identity.v2",
            "runtime_identity_schema": runtime_identity.get("schema_version"),
            "status": runtime_identity.get("status", "ready"),
            "backend": runtime_identity.get("backend", "llama_server_local"),
            "managed": bool(runtime_identity.get("managed", True)),
            "model_id": model_id,
            "model_revision": model_revision or runtime_identity.get("model_revision"),
            "port": runtime_identity.get("port"),
            "process_id": runtime_identity.get("pid"),
            "pid": runtime_identity.get("pid"),
            "model_config_sha256": file_digest(effective_model_path),
            "server_command_sha256": runtime_identity.get("server_command_sha256"),
            "model_artifact_manifest_sha256": gguf_sha,
            "model_artifact_file_count": file_count,
            "gguf_sha256": gguf_sha,
            "gguf_path": runtime_identity.get("gguf_path"),
            "gguf_filename": runtime_identity.get("gguf_filename"),
            "mmproj_sha256": runtime_identity.get("mmproj_sha256"),
            "mtp_draft_path": runtime_identity.get("mtp_draft_path"),
            "mtp_draft_sha256": runtime_identity.get("mtp_draft_sha256"),
            "mtp_draft_n_max": runtime_identity.get("mtp_draft_n_max"),
            "mtp_draft_active": bool(runtime_identity.get("mtp_draft_active", False)),
            "binary_sha256": runtime_identity.get("binary_sha256"),
            "binary_path": runtime_identity.get("binary_path"),
            "binary_source": runtime_identity.get("binary_source"),
            "release_tag": runtime_identity.get("release_tag"),
            "platform_key": runtime_identity.get("platform_key"),
            "gpu_backend": runtime_identity.get("gpu_backend"),
            "context_size": runtime_identity.get("context_size"),
            "n_gpu_layers": runtime_identity.get("n_gpu_layers"),
            "parallel_slots": runtime_identity.get("parallel_slots"),
            "cache_mode": runtime_identity.get("cache_mode"),
            "kv_cache_type": runtime_identity.get("kv_cache_type"),
            "flash_attention": runtime_identity.get("flash_attention"),
            "parametric_adaptation": runtime_identity.get("parametric_adaptation") or {
                "mode": "base_only",
                "adapter_path": None,
            },
            "created_at": created_at,
        }
        target = receipt_dir / f"llama-server-identity-{trial_id}.json"
        write_new_json(target, payload)
        receipt_paths[trial_id] = target
    return receipt_paths


def _load_reusable_raw_observations(
    reuse_raw_run: Path,
    plan: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[tuple[str, str, int | None], dict[str, Any]]]:
    """Load verified completed raw_model observations from a pinned retained run."""
    from agronomy_agent.final_evaluation import normalized_worker_case_hash
    from agronomy_agent.release_eval_reanalysis import read_completed_run

    source = read_completed_run(reuse_raw_run)
    source_plan = source["plan"]
    if (
        source_plan.get("model", {}).get("id") != plan["model"].get("id")
        or source_plan.get("model", {}).get("revision") != plan["model"].get("revision")
    ):
        raise ValueError("--reuse-raw-run model id/revision does not match target plan")
    source_cases = {
        (case["suite_id"], case["case_id"]): case for case in source_plan.get("cases") or []
    }
    indexed: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    default_max = (source_plan.get("sampling") or {}).get("raw_model_max_tokens") or (
        source_plan.get("sampling") or {}
    ).get("max_tokens")
    for row in source["observations"]:
        if row.get("arm_id") != "raw_model" or row.get("status") != "completed":
            continue
        case = source_cases.get((row.get("suite_id"), row.get("case_id")))
        if case is None:
            continue
        req_max = (row.get("execution_metadata") or {}).get("requested_max_tokens") or default_max
        key = (str(row.get("trial_id")), normalized_worker_case_hash(case), req_max)
        indexed.setdefault(key, row)
    provenance = {
        "source_run_id": source_plan.get("run_id"),
        "source_plan_sha256": plan_identity(source_plan),
        "source_retention_sha256": file_digest(source["directory"] / "retention.json"),
        "indexed_raw_observations": len(indexed),
    }
    return provenance, indexed


def _project_reused_raw_observation(
    source_row: Mapping[str, Any],
    *,
    cell: Mapping[str, Any],
    case: Mapping[str, Any],
    source_info: Mapping[str, Any],
) -> dict[str, Any]:
    """Project a pinned completed raw_model observation into the target cell."""
    skip_keys = {
        "plan_sha256",
        "record_sha256",
        "retained_artifacts",
        "independent_score",
        "lexical_diagnostic",
        "planned_input_binding",
        "worker_input_binding",
        "deduplicated_from_case_id",
        "deduplicated_from_suite_id",
        "deduplicated_from_observation_id",
        "deduplication_role",
        "canonical_execution_key",
    }
    projected = {
        key: deepcopy(value)
        for key, value in source_row.items()
        if key not in skip_keys
    }
    projected["reused_raw_observation"] = {
        "source_run_id": source_info["source_run_id"],
        "source_plan_sha256": source_info["source_plan_sha256"],
        "source_observation_id": source_row.get("observation_id"),
        "source_case_id": source_row.get("case_id"),
    }
    projected.update(
        {
            key: value
            for key, value in cell.items()
            if key not in {"comparison_cohort", "task_input_sha256", "task_input_status"}
        }
    )
    projected["review_required"] = case["review_required"]
    return projected


def apply_execution_overrides(
    plan: dict[str, Any],
    registry: Mapping[str, Any],
    *,
    raw_max_tokens: int | None = None,
    deduplicate_questions: bool = False,
    process_policy: str = DEFAULT_PROCESS_POLICY,
    parallel_slots: int = 1,
    allow_mtp_in_eval: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Record explicit process policy, parallel slots, raw_model budget, and deduplication in the plan."""
    process_policy = validate_process_policy(process_policy)
    parallel_slots = validate_parallel_slots(parallel_slots)
    sampling = {
        **plan["sampling"],
        "process_policy": process_policy,
        "llama_server_parallel_slots": parallel_slots,
    }
    execution_policy = {
        **(plan.get("execution_policy") or {}),
        "process_policy": process_policy,
        "llama_server_parallel_slots": parallel_slots,
        "prompt_cache_enabled": False,
        "seed": registry["seed"],
    }
    if allow_mtp_in_eval:
        execution_policy["allow_mtp_in_eval"] = True
    if raw_max_tokens is not None:
        if isinstance(raw_max_tokens, bool) or not isinstance(raw_max_tokens, int) or raw_max_tokens <= 0:
            raise ValueError("raw_max_tokens must be a positive integer")
        max_tokens_by_arm = {
            arm: (raw_max_tokens if arm == "raw_model" else registry["max_tokens"])
            for arm in registry["arms"]
        }
        sampling = {
            **sampling,
            "raw_model_max_tokens": raw_max_tokens,
            "max_tokens_by_arm": max_tokens_by_arm,
        }
    else:
        max_tokens_by_arm = None

    plan = {
        **plan,
        "sampling": sampling,
        "execution_policy": execution_policy,
    }

    if deduplicate_questions or "final_inventory" in plan:
        from agronomy_agent.final_evaluation import build_execution_deduplication_plan

        dedup_plan = build_execution_deduplication_plan(
            plan,
            max_tokens_by_arm=max_tokens_by_arm,
            enabled=deduplicate_questions,
        )
        plan = {**plan, "execution_deduplication": dedup_plan["summary"]}
        return plan, dedup_plan
    return plan, None


def run_suite(
    *,
    registry_path: Path,
    profile: str,
    output_dir: Path,
    run_id: str,
    resume: bool = False,
    limit: int | None = None,
    reference_path: Path | None = None,
    reviews_path: Path | None = None,
    model_rubrics_path: Path | None = None,
    model_policy_path: Path | None = None,
    comparison_cohort: str | None = None,
    stop_policy_path: Path | None = None,
    raw_max_tokens: int | None = None,
    deduplicate_questions: bool | None = None,
    model_config_path: Path | None = None,
    process_policy: str = DEFAULT_PROCESS_POLICY,
    parallel_slots: int = 1,
    reuse_raw_run: Path | None = None,
    allow_mtp_in_eval: bool = False,
) -> dict[str, Any]:
    process_policy = validate_process_policy(process_policy)
    parallel_slots = validate_parallel_slots(parallel_slots)
    entry_unix, entry_monotonic = time.time(), time.monotonic()
    stop_input = read_stop_policy(stop_policy_path)
    stop_policy = stop_input["policy"] if stop_input else None
    registry = load_effective_registry(registry_path, model_config_path=model_config_path)
    effective_deduplicate = (
        ("final_inventory" in registry or bool(registry.get("deduplicate_questions", False)))
        if deduplicate_questions is None
        else bool(deduplicate_questions)
    )
    external_inputs = {}
    if "external_generation" in registry:
        from agronomy_agent.release_eval_external import read_external_inputs
        external_inputs = read_external_inputs(registry["external_generation"], ROOT)
    if profile == "release" and reference_path is None:
        raise ValueError("release profile requires a retained full reference report")
    if reference_path is not None and profile not in {"baseline", "release"}:
        raise ValueError("reference comparison requires a complete model profile")
    reference = load_retained_report(reference_path) if reference_path else None
    reviews_bytes = reviews_path.read_bytes() if reviews_path else None
    reviews = (
        [
            json.loads(line)
            for line in reviews_bytes.decode("utf-8").splitlines()
            if line.strip()
        ]
        if reviews_bytes is not None
        else []
    )
    if any(not isinstance(row, dict) for row in reviews):
        raise ValueError("review input must contain JSON objects")
    controller = read_controller_inputs(rubrics_path=model_rubrics_path, policy_path=model_policy_path)
    plan = bind_controller_inputs(
        build_plan(
            registry,
            profile=profile,
            run_id=run_id,
            limit=limit,
            process_policy=process_policy,
            parallel_slots=parallel_slots,
        ),
        controller,
        comparison_cohort,
    )
    plan, dedup_plan = apply_execution_overrides(
        plan,
        registry,
        raw_max_tokens=raw_max_tokens,
        deduplicate_questions=effective_deduplicate,
        process_policy=process_policy,
        parallel_slots=parallel_slots,
        allow_mtp_in_eval=allow_mtp_in_eval,
    )
    reusable_raw_info: dict[str, Any] | None = None
    reusable_raw_by_key: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    if reuse_raw_run is not None:
        reusable_raw_info, reusable_raw_by_key = _load_reusable_raw_observations(
            reuse_raw_run, plan
        )
        plan = {
            **plan,
            "execution_policy": {
                **plan["execution_policy"],
                "reused_raw_run": reusable_raw_info,
            },
        }
    if reference is not None and "final_inventory" in plan and (
        reference.get("suite_id") != plan["suite_id"]
        or reference.get("cohort_sha256") != plan["cohort_sha256"]
        or (reference.get("final_suite_coverage") or {}).get("status") != "complete"
    ):
        raise ValueError("final evaluation reference must cover the same complete final catalog")
    if external_inputs:
        from agronomy_agent.release_eval_external import validate_external_plan
        plan["external_admission"] = validate_external_plan(external_inputs, plan)
    model_bytes = checked_path(ROOT, registry["model_config"]).read_bytes()
    if hashlib.sha256(model_bytes).hexdigest() != plan["model"]["config_sha256"]:
        raise ValueError("model config changed during planning")
    model_snapshot = yaml.safe_load(model_bytes)
    rag_bytes = checked_path(ROOT, registry["rag_config"]).read_bytes()
    if hashlib.sha256(rag_bytes).hexdigest() != plan["rag_config_sha256"]:
        raise ValueError("RAG config changed during planning")
    rag_snapshot = yaml.safe_load(rag_bytes)
    if "controller_inputs" in plan or stop_input:
        runtime_rag = {**rag_snapshot, "private_knowledge": {"enabled": False, "required": False}}
        plan["effective_runtime_inputs"] = {
            "rag_sha256": hashlib.sha256(yaml.safe_dump(runtime_rag, sort_keys=True).encode()).hexdigest(),
            "model_trial_sha256": {
                f"trial-{trial:03d}": hashlib.sha256(yaml.safe_dump(
                    {**model_snapshot, "seed": registry["seed"] + trial - 1, "prompt_cache_enabled": False}, sort_keys=True).encode()).hexdigest()
                for trial in range(1, registry["profiles"][profile]["trials"] + 1)
            },
        }
        plan["editor_runtime_contracts"] = {trial: _editor_runtime_contract(
            {**model_snapshot, "seed": registry["seed"] + index, "prompt_cache_enabled": False}, config_sha)
            for index, (trial, config_sha) in enumerate(plan["effective_runtime_inputs"]["model_trial_sha256"].items())}
    plan["environment"] = environment_identity()
    plan["reference_sha256"] = digest(reference) if reference else None
    plan["reviews_sha256"] = (
        hashlib.sha256(reviews_bytes).hexdigest() if reviews_bytes is not None else None
    )
    plan = bind_stop_policy(plan, stop_input, registry["whole_run_timeout_seconds"])
    plan_sha256 = plan_identity(plan)
    output_dir = output_dir.resolve()
    if stop_policy and not (resume and (output_dir / "report.json").is_file()):
        payloads = [(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode(),
                    stop_input["bytes"], *[item["bytes"] for item in controller.values()]]
        payloads += [yaml.safe_dump({**rag_snapshot, "private_knowledge": {"enabled": False, "required": False}}, sort_keys=True).encode()]
        payloads += [yaml.safe_dump({**model_snapshot, "seed": registry["seed"] + trial - 1,
                         "prompt_cache_enabled": False}, sort_keys=True).encode()
                     for trial in range(1, registry["profiles"][profile]["trials"] + 1)]
        if reviews_bytes is not None:
            payloads.append(reviews_bytes)
        if reference is not None:
            payloads.append((json.dumps(reference, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())
        charge = sum(((len(raw) + 4095) // 4096) * 4096 for raw in payloads) + 8192
        probe = output_dir if output_dir.exists() else next(parent for parent in output_dir.parents if parent.exists())
        free = os.statvfs(probe).f_bavail * os.statvfs(probe).f_frsize
        if (max(len(raw) for raw in payloads) > stop_policy["file_hardcap_bytes"]
                or charge + stop_policy["finalization_reserve_bytes"] >= stop_policy["retention_budget_bytes"]
                or free - charge < stop_policy["minimum_free_bytes"] + stop_policy["finalization_reserve_bytes"]):
            raise ValueError("bounded preparation preflight capacity refused before output")
        if not resume and time.monotonic() - entry_monotonic >= registry["whole_run_timeout_seconds"] - stop_policy["finalization_reserve_seconds"]:
            raise ValueError("bounded preparation deadline expired before output")
    if output_dir.exists() and any(output_dir.iterdir()) and not resume:
        raise ValueError(
            "output directory must be new; use exact-identity resume or a successor run"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / ".run.lock").open("a") as lock, _owned_cancellation(stop_policy is not None):
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another owner holds this evaluation run") from exc
        if (output_dir / "startup-stop.json").exists():
            raise ValueError("terminal startup stop requires a successor run")

        def preparation_guard(path, raw):
            if stop_policy:
                _parent_write_guard(output_dir, stop_policy, path=path, extra=raw)
                if time.monotonic() - entry_monotonic >= registry["whole_run_timeout_seconds"] - stop_policy["finalization_reserve_seconds"]:
                    raise _PolicyStop("preparation_deadline")
        try:
            saved_plan = output_dir / "plan.json"
            if saved_plan.is_file():
                if not resume or json.loads(saved_plan.read_text()) != plan:
                    raise ValueError("resume identity differs from frozen plan")
            else:
                if resume and any(
                    path.name != ".run.lock" for path in output_dir.iterdir()
                ):
                    raise ValueError(
                        "cannot resume a directory without a valid frozen plan"
                    )
                preparation_guard(saved_plan, (json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())
                write_new_json(saved_plan, plan)
            if (output_dir / "report.json").is_file():
                return load_retained_report(output_dir)
            bounded_clock = None
            if stop_input:
                frozen_stop = output_dir / "stop-policy.private.json"
                if frozen_stop.exists():
                    if frozen_stop.is_symlink() or frozen_stop.read_bytes() != stop_input["bytes"]:
                        raise ValueError("frozen stop policy bytes changed")
                else:
                    preparation_guard(frozen_stop, stop_input["bytes"])
                    with frozen_stop.open("xb") as handle:
                        handle.write(stop_input["bytes"])
                        handle.flush()
                        os.fsync(handle.fileno())
                bounded_clock = _bounded_clock(output_dir / "run-clock.json", plan_sha256=plan_sha256,
                    policy_sha256=stop_input["sha256"], budget=registry["whole_run_timeout_seconds"],
                    entry_unix=entry_unix, resume=resume)
            for name, item in controller.items():
                suffix = "jsonl" if name == "rubrics" else "json"
                path = output_dir / f"model-{name}.private.{suffix}"
                if path.exists():
                    if path.is_symlink() or path.read_bytes() != item["bytes"]:
                        raise ValueError("frozen controller bytes changed")
                else:
                    preparation_guard(path, item["bytes"])
                    with path.open("xb") as handle:
                        handle.write(item["bytes"])

            frozen_external = {}
            for name, item in external_inputs.items():
                path = output_dir / f"external-{name}.private.json"
                if path.exists():
                    if path.is_symlink() or path.read_bytes() != item["bytes"]:
                        raise ValueError("frozen external control bytes changed")
                else:
                    preparation_guard(path, item["bytes"])
                    with path.open("xb") as handle:
                        handle.write(item["bytes"])
                frozen_external[name] = {"path": str(path), "sha256": item["sha256"]}

            def verify_prospective_inputs():
                if external_inputs:
                    current_external = read_external_inputs(registry["external_generation"], ROOT)
                    if any(current_external[name]["bytes"] != item["bytes"] or
                           file_digest(Path(frozen_external[name]["path"])) != item["sha256"]
                           for name, item in external_inputs.items()):
                        raise ValueError("prospective external controls changed")
                if stop_input:
                    current_stop = read_stop_policy(stop_policy_path)
                    if current_stop["bytes"] != stop_input["bytes"] or (output_dir / "stop-policy.private.json").read_bytes() != stop_input["bytes"]:
                        raise ValueError("bounded stop policy bytes changed")
                if "controller_inputs" not in plan:
                    if not stop_input:
                        return
                if source_identity()["source_sha256"] != plan["source"]["source_sha256"] or controlled_inputs(registry) != plan["auxiliary_inputs"] or digest(load_effective_registry(registry_path, model_config_path=model_config_path)) != plan["registry_sha256"]:
                    raise ValueError("prospective source or controlled inputs changed")
                if file_digest(checked_path(ROOT, registry["model_config"])) != plan["model"]["config_sha256"] or file_digest(checked_path(ROOT, registry["rag_config"])) != plan["rag_config_sha256"]:
                    raise ValueError("prospective runtime inputs changed")
                current = read_controller_inputs(rubrics_path=model_rubrics_path, policy_path=model_policy_path)
                for name, item in controller.items():
                    suffix = "jsonl" if name == "rubrics" else "json"
                    path = output_dir / f"model-{name}.private.{suffix}"
                    if current[name]["bytes"] != item["bytes"] or path.is_symlink() or file_digest(path) != item["sha256"]:
                        raise ValueError("prospective controller bytes changed")
                if runtime_ready and "effective_runtime_inputs" in plan:
                    if file_digest(public_rag) != plan["effective_runtime_inputs"]["rag_sha256"] or any(
                        file_digest(effective / f"model-{trial_id}.yaml") != expected
                        for trial_id, expected in plan["effective_runtime_inputs"]["model_trial_sha256"].items()
                    ):
                        raise ValueError("prospective effective runtime bytes changed")
            runtime_ready = False
            verify_prospective_inputs()
            if reviews_bytes is not None:
                frozen_reviews = output_dir / "reviews.private.jsonl"
                if frozen_reviews.exists():
                    if (
                        frozen_reviews.is_symlink()
                        or frozen_reviews.read_bytes() != reviews_bytes
                    ):
                        raise ValueError("frozen review input differs from planned bytes")
                else:
                    preparation_guard(frozen_reviews, reviews_bytes)
                    with frozen_reviews.open("xb") as handle:
                        handle.write(reviews_bytes)
            if reference is not None:
                frozen_reference = output_dir / "reference-report.json"
                if frozen_reference.exists():
                    if (
                        digest(json.loads(frozen_reference.read_text()))
                        != plan["reference_sha256"]
                    ):
                        raise ValueError("frozen reference differs from planned bytes")
                else:
                    preparation_guard(frozen_reference, (json.dumps(reference, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())
                    write_new_json(frozen_reference, reference)
            effective = output_dir / "effective"
            effective.mkdir(exist_ok=True)
            rag = dict(rag_snapshot)
            rag["private_knowledge"] = {"enabled": False, "required": False}
            public_rag = effective / "public-rag.yaml"
            if not public_rag.exists():
                preparation_guard(public_rag, yaml.safe_dump(rag, sort_keys=True).encode())
            _effective_yaml(public_rag, rag)
            for trial in range(1, registry["profiles"][profile]["trials"] + 1):
                path = effective / f"model-trial-{trial:03d}.yaml"
                model = dict(model_snapshot)
                model["seed"] = registry["seed"] + trial - 1
                model["prompt_cache_enabled"] = False
                if not path.exists():
                    preparation_guard(path, yaml.safe_dump(model, sort_keys=True).encode())
                _effective_yaml(path, model)
            if "controller_inputs" in plan or stop_input:
                expected_runtime = plan["effective_runtime_inputs"]
                if file_digest(public_rag) != expected_runtime["rag_sha256"] or any(
                    file_digest(effective / f"model-{trial_id}.yaml") != expected
                    for trial_id, expected in expected_runtime["model_trial_sha256"].items()
                ):
                    raise ValueError("effective runtime bytes differ from frozen inputs")
            runtime_ready = True
            clock_path = output_dir / "run-clock.json"
            if not clock_path.exists():
                write_new_json(
                    clock_path,
                    {"started_unix_seconds": time.time(), "plan_sha256": plan_sha256},
                )
            clock = json.loads(clock_path.read_text())
            if clock.get("plan_sha256") != plan_sha256:
                raise ValueError("run deadline source binding differs")
            if bounded_clock:
                deadline = entry_monotonic + bounded_clock["deadline_unix_seconds"] - entry_unix
            else:
                remaining_budget = registry["whole_run_timeout_seconds"] - max(
                    0, time.time() - clock["started_unix_seconds"]
                )
                deadline = time.monotonic() + max(0, remaining_budget)
        except (ValueError, OSError, KeyboardInterrupt) as exc:
            if stop_policy and not (output_dir / "report.json").exists():
                record = {"schema_version": "open_agronomy_agent.startup_stop.v1",
                          "plan_sha256": plan_sha256, "policy_sha256": stop_input["sha256"],
                          "reason": str(exc) or "owner_cancelled", "disposition": "terminal_startup_stop",
                          "new_dispatch_occurred": False, "qualification_granted": False}
                record["record_sha256"] = digest(record)
                raw = (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
                try:
                    _parent_write_guard(output_dir, {**stop_policy, "finalization_reserve_bytes": 1},
                                        path=output_dir / "startup-stop.json", extra=raw)
                    write_new_json(output_dir / "startup-stop.json", record)
                except (OSError, ValueError):
                    pass  # Missing/partial seal is refused; never invent startup authority.
            raise
        components_path, observations_path = (
            output_dir / "components.jsonl",
            output_dir / "observations.jsonl",
        )
        components = _ledger(components_path, plan_sha256=plan_sha256)
        rows = _ledger(observations_path, plan_sha256=plan_sha256)
        stopped = None

        def dispatch_remaining():
            if stop_policy:
                _capacity(output_dir, stop_policy)
                remaining = deadline - time.monotonic() - stop_policy["finalization_reserve_seconds"]
                if remaining <= 0:
                    raise _PolicyStop("dispatch_deadline")
                return remaining
            return deadline - time.monotonic()

        ledger_lock = threading.Lock()
        llama_manager: Any | None = None
        receipt_tempdir: tempfile.TemporaryDirectory[str] | None = None
        llama_base_env: dict[str, str] = {}
        llama_trial_receipts: dict[str, Path] = {}
        worker_pool: _PersistentWorkerPool | None = None

        def _ensure_llama_server_for_matrix(pending_cells: list[dict[str, Any]]) -> None:
            nonlocal llama_manager, receipt_tempdir, llama_base_env, llama_trial_receipts
            if llama_base_env or llama_manager is not None:
                return
            if not any(cell.get("backend") == "llama_server" for cell in pending_cells):
                return
            from agronomy_agent.inference import (
                LlamaServerManager,
                resolve_external_llm_api_key,
                resolve_external_llm_base_url,
                resolve_local_gguf,
            )

            external_url = resolve_external_llm_base_url()
            if external_url:
                llama_base_env = {
                    "AGRONOMY_AGENT_MODEL_BACKEND": "llama_server",
                    "AGRONOMY_LLM_BASE_URL": external_url,
                    "AGRONOMY_AGENT_MODEL_BASE_URL": external_url,
                    "AGRONOMY_EVAL_LLAMA_PARALLEL_SLOTS": str(parallel_slots),
                }
                external_key = resolve_external_llm_api_key()
                if external_key:
                    llama_base_env["AGRONOMY_LLM_API_KEY"] = external_key
                    llama_base_env["AGRONOMY_AGENT_MODEL_API_KEY"] = external_key
                return

            serving_model_id = str(
                model_snapshot.get("serving_model_id") or model_snapshot["model_id"]
            )
            raw_mtp_n_max = model_snapshot.get("mtp_draft_n_max")
            mtp_draft_n_max = int(raw_mtp_n_max) if raw_mtp_n_max is not None else None
            model_spec = resolve_local_gguf(
                serving_model_id,
                use_mtp_draft=bool(allow_mtp_in_eval),
                require_mtp_draft=bool(allow_mtp_in_eval),
                mtp_draft_n_max=mtp_draft_n_max,
            )
            per_slot_ctx = int(
                (model_snapshot.get("context_management") or {}).get("context_limit_tokens")
                or model_spec.context_size
                or 8192
            )
            llama_manager = LlamaServerManager()
            handle = llama_manager.ensure_running(
                model_spec,
                context_size=per_slot_ctx * parallel_slots,
                parallel_slots=parallel_slots,
                cache_mode="eval",
                batch_size=2048 if parallel_slots > 1 else None,
                ubatch_size=512 if parallel_slots > 1 else None,
                allow_mtp_in_eval=bool(allow_mtp_in_eval),
            )
            receipt_tempdir = tempfile.TemporaryDirectory(prefix="oa-llama-eval-receipts-")
            llama_trial_receipts = _write_llama_server_identity_receipts(
                runtime_identity=llama_manager.runtime_identity(),
                effective_dir=effective,
                trials=registry["profiles"][profile]["trials"],
                model_id=serving_model_id,
                model_revision=plan["model"].get("revision"),
                receipt_dir=Path(receipt_tempdir.name),
            )
            llama_base_env = {
                "AGRONOMY_AGENT_MODEL_BACKEND": "llama_server",
                "AGRONOMY_LLM_BASE_URL": handle.base_url,
                "AGRONOMY_AGENT_MODEL_BASE_URL": handle.base_url,
                "AGRONOMY_EVAL_LLAMA_PARALLEL_SLOTS": str(parallel_slots),
                "AGRONOMY_EVAL_ALLOW_MTP_DRAFT": "1" if allow_mtp_in_eval else "0",
            }
            if handle.api_key:
                llama_base_env["AGRONOMY_LLM_API_KEY"] = handle.api_key
                llama_base_env["AGRONOMY_AGENT_MODEL_API_KEY"] = handle.api_key

        def _env_for_cell(cell: Mapping[str, Any]) -> dict[str, str] | None:
            if cell.get("backend") not in {"llama_server", "openai_compatible"}:
                return None
            env = dict(llama_base_env)
            receipt_path = llama_trial_receipts.get(str(cell.get("trial_id")))
            if receipt_path is not None:
                env["AGRONOMY_AGENT_MODEL_IDENTITY_RECEIPT"] = str(receipt_path)
                env["AGRONOMY_EVAL_LLAMA_RUNTIME_IDENTITY_PATH"] = str(receipt_path)
            return env or None

        def dispatch(spec, *, timeout, extra_env=None):
            if stop_policy:
                spec["execution_guard"] = {"directory": str(output_dir), "policy": stop_policy,
                    "deadline_monotonic": deadline - stop_policy["finalization_reserve_seconds"]}
            try:
                if (
                    worker_pool is not None
                    and spec.get("kind") == "product"
                    and spec["cell"]["backend"] != "codex_app_server"
                ):
                    if extra_env:
                        return worker_pool.execute(spec, timeout=timeout, extra_env=extra_env)
                    return worker_pool.execute(spec, timeout=timeout)
                if extra_env:
                    return _subprocess_cell(spec, timeout=timeout, extra_env=extra_env)
                return _subprocess_cell(spec, timeout=timeout)
            except _PolicyStop:
                raise
            except KeyboardInterrupt:
                if not stop_policy:
                    raise
                return {"status": "interrupted", "error_type": "OwnerCancelled",
                        "checks": [{"id": "owner_cancellation", "passed": False}]}
            except Exception as exc:
                if not stop_policy:
                    raise
                return {"status": "failed", "error_type": type(exc).__name__,
                        "error": str(exc), "checks": [{"id": "worker_exception", "passed": False}]}

        try:
            if process_policy == "persistent_worker":
                worker_pool = _PersistentWorkerPool(output_dir)
            if stop_policy:
                for previous in components:
                    _attempt_stop(previous, plan, product=False)
                for previous in rows:
                    _attempt_stop(previous, plan, product=True)
            completed_components = {row["component"] for row in components}
            for kind in registry["required_components"]:
                if kind in completed_components:
                    continue
                verify_prospective_inputs()
                remaining = dispatch_remaining()
                timeout = min(registry["cell_timeout_seconds"], max(0.01, remaining))
                spec = {
                    "kind": kind,
                    "directory": str(output_dir / "components" / kind),
                    "registry": registry,
                    "profile": profile,
                    "rag_config": str(public_rag),
                    "timeout": timeout,
                }
                result = (
                    dispatch(spec, timeout=timeout)
                    if remaining > 0
                    else {"status": "failed", "error_type": "WholeRunDeadline"}
                )
                result["component"] = kind
                if result.get("status") == "failed":
                    result["status"] = "blocked"
                _bind_artifacts(result, Path(spec["directory"]), output_dir)
                result["receipt_sha256"] = digest(result)
                record = _seal_record(result, plan_sha256)
                _append(components_path, record, guard={"directory": str(output_dir), "policy": stop_policy} if stop_policy else None)
                components.append(record)
                if stop_policy:
                    _attempt_stop(record, plan, product=False)
                print(
                    json.dumps({"component": kind, "status": result["status"]}), flush=True
                )
            done = {row["observation_id"] for row in rows}
            records_by_obs_id = {row["observation_id"]: row for row in rows}
            cases = {(case["suite_id"], case["case_id"]): case for case in plan["cases"]}
            matrix = list(plan["matrix"])
            use_dedup = bool(effective_deduplicate and dedup_plan is not None)
            primary_obs_ids = (
                {primary["observation_id"] for primary in dedup_plan["primary_by_key"].values()}
                if use_dedup
                else set()
            )

            def _score_and_bind_result(
                cell: Mapping[str, Any],
                case: Mapping[str, Any],
                result: dict[str, Any],
                *,
                spec_dir: Path | None,
                reused_raw: bool = False,
            ) -> tuple[dict[str, Any], str | None]:
                obs_id = cell["observation_id"]
                binding_error = None
                exposure_binding = None
                if ("controller_inputs" in plan or stop_input) and not reused_raw:
                    result["planned_input_binding"] = {key: cell.get(key) for key in ("comparison_cohort", "task_input_sha256", "task_input_status")}
                    result["worker_input_binding"] = {key: result.get(key) for key in ("observation_id", "case_id", "case_sha256", "suite_id", "arm_id", "trial_id", "backend", "model_id", "model_revision", "analysis_condition", "comparison_cohort", "task_input_sha256", "status")}
                    result["planned_input_binding"]["source_case_sha256"] = cell["case_sha256"]
                    result["planned_input_binding"]["worker_case_sha256"] = digest(worker_case(case))
                    try:
                        for key in ("observation_id", "case_id", "case_sha256", "suite_id", "arm_id", "trial_id", "backend"):
                            expected_identity = digest(worker_case(case)) if key == "case_sha256" and result.get("schema_version") == "open_agronomy_agent.release_product_cell.v1" else cell[key]
                            if result.get(key) is not None and result[key] != expected_identity:
                                raise ValueError("observed worker cell identity differs: " + key)
                        if "controller_inputs" in plan:
                            exposure_binding = validate_task_exposure(case, cell["arm_id"], result.get("task_exposure"))
                        runtime_status = validate_worker_runtime(plan, cell, result)
                        result["runtime_input_binding_status"] = runtime_status
                        expected_condition = planned_analysis_condition(plan, cell)
                        for key in ("model_id", "model_revision"):
                            expected_value = plan["model"]["id" if key == "model_id" else "revision"]
                            if result.get(key) is not None and result[key] != expected_value:
                                raise ValueError("observed worker model identity differs: " + key)
                        if result.get("analysis_condition") is not None:
                            if result["analysis_condition"] != expected_condition:
                                raise ValueError("observed worker analysis condition differs")
                        elif runtime_status == "verified_worker_config_bytes":
                            result["analysis_condition"] = expected_condition
                            result["analysis_condition_scope"] = "source verified before dispatch; worker config bytes observed; actual model/runtime qualification remains separate"
                        if exposure_binding is not None and exposure_binding["task_input_sha256"] is not None and exposure_binding["task_input_sha256"] != cell["task_input_sha256"]:
                            raise ValueError("planned and exposed task input mismatch")
                    except ValueError as exc:
                        binding_error = str(exc)
                        exposure_binding = {"task_input_sha256": None, "status": "failed_input_binding"}
                        result["status"] = "failed"
                        result.setdefault("checks", []).append({"id": "shared_task_exposure", "passed": False, "detail": binding_error})
                result.update({key: value for key, value in cell.items() if key not in {"comparison_cohort", "task_input_sha256", "task_input_status"}})
                if exposure_binding is not None:
                    result.update(task_input_sha256=exposure_binding["task_input_sha256"],
                                  comparison_cohort=comparison_cohort if exposure_binding["task_input_sha256"] is not None else None,
                                  task_input_status=exposure_binding["status"])
                result["review_required"] = case["review_required"]
                turns = result.get("turns") or []
                answer = str(turns[-1].get("answer") or "") if turns else ""
                result["answer_sha256"] = digest(answer) if turns else None
                if (
                    case.get("scoring_method") == "numeric_tolerance"
                    or (case.get("scoring") or {}).get("method") == "numeric_tolerance"
                ):
                    from agronomy_agent.evals import score_item_numeric

                    result["independent_score"] = score_item_numeric(
                        answer, case if case.get("scoring_method") else case["scoring"]
                    )
                    # A numeric task scores a failed completion as an observed
                    # zero rather than disappearing from the denominator.
                    if cell["arm_id"] == "production_full":
                        result.setdefault("checks", []).append(
                            {
                                "id": "independent_numeric_contract",
                                "passed": result["independent_score"]["score"] == 100.0,
                                "detail": result["independent_score"],
                            }
                        )
                elif (
                    case.get("required_patterns")
                    or case.get("forbidden_patterns")
                    or case.get("ask_for_patterns")
                ):
                    from agronomy_agent.evals import score_item_agribench_proxy

                    result["lexical_diagnostic"] = score_item_agribench_proxy(
                        answer, case
                    )
                if use_dedup:
                    result["canonical_execution_key"] = dedup_plan["key_by_observation_id"][obs_id]
                    result["deduplication_role"] = "primary"
                if spec_dir is not None:
                    _bind_artifacts(result, spec_dir, output_dir)
                record = _seal_record(result, plan_sha256)
                return record, binding_error

            def _project_aliases_locked(obs_id: str, trial_id: str) -> None:
                if not use_dedup:
                    return
                alias_cells = dedup_plan["aliases_by_primary_id"].get(obs_id, ())
                if not alias_cells:
                    return
                from agronomy_agent.final_evaluation import project_deduplicated_observation

                primary_record = records_by_obs_id[obs_id]
                exec_key = dedup_plan["key_by_observation_id"][obs_id]
                for alias_cell in alias_cells:
                    alias_obs_id = alias_cell["observation_id"]
                    if alias_obs_id in done:
                        continue
                    verify_prospective_inputs()
                    alias_case = cases[(alias_cell["suite_id"], alias_cell["case_id"])]
                    projected = project_deduplicated_observation(
                        primary_record,
                        alias_cell=alias_cell,
                        alias_case=alias_case,
                        execution_key=exec_key,
                        plan=plan,
                        comparison_cohort=comparison_cohort,
                    )
                    alias_record = _seal_record(projected, plan_sha256)
                    _append(observations_path, alias_record, guard={"directory": str(output_dir), "policy": stop_policy} if stop_policy else None)
                    rows.append(alias_record)
                    done.add(alias_obs_id)
                    records_by_obs_id[alias_obs_id] = alias_record
                    if stop_policy:
                        _attempt_stop(alias_record, plan, product=True)
                    print(
                        json.dumps(
                            {
                                "observed": len(rows),
                                "planned": len(matrix),
                                "case_id": alias_cell["case_id"],
                                "trial_id": trial_id,
                                "status": alias_record["status"],
                                "deduplicated_from_case_id": primary_record["case_id"],
                            }
                        ),
                        flush=True,
                    )

            def _record_primary_locked(
                cell: Mapping[str, Any],
                case: Mapping[str, Any],
                result: dict[str, Any],
                *,
                trial_id: str,
                spec_dir: Path | None,
                reused_raw: bool = False,
            ) -> None:
                obs_id = cell["observation_id"]
                record, binding_error = _score_and_bind_result(
                    cell, case, result, spec_dir=spec_dir, reused_raw=reused_raw
                )
                _append(observations_path, record, guard={"directory": str(output_dir), "policy": stop_policy} if stop_policy else None)
                rows.append(record)
                done.add(obs_id)
                records_by_obs_id[obs_id] = record
                if stop_policy:
                    _attempt_stop(record, plan, product=True)
                if binding_error is not None:
                    raise ValueError("retained attempted worker input binding failed: " + binding_error)
                print(
                    json.dumps(
                        {
                            "observed": len(rows),
                            "planned": len(matrix),
                            "case_id": cell["case_id"],
                            "trial_id": trial_id,
                            "status": result["status"],
                            **({"reused_raw": True} if reused_raw else {}),
                        }
                    ),
                    flush=True,
                )
                _project_aliases_locked(obs_id, trial_id)

            def _match_reusable_raw(cell: Mapping[str, Any], case: Mapping[str, Any], cell_max_tokens: int) -> dict[str, Any] | None:
                if not reusable_raw_by_key or cell.get("arm_id") != "raw_model":
                    return None
                from agronomy_agent.final_evaluation import normalized_worker_case_hash

                key = (str(cell["trial_id"]), normalized_worker_case_hash(case), cell_max_tokens)
                return reusable_raw_by_key.get(key)

            def _build_cell_spec(cell: Mapping[str, Any], case: Mapping[str, Any], trial_id: str, cell_max_tokens: int) -> dict[str, Any]:
                obs_id = cell["observation_id"]
                return {
                    "kind": "product",
                    "directory": str(output_dir / "cells" / obs_id),
                    "cell": {key: value for key, value in cell.items() if key not in {"comparison_cohort", "task_input_sha256", "task_input_status"}},
                    "case": worker_case(case),
                    "model_config": str(effective / f"model-{trial_id}.yaml"),
                    "rag_config": str(public_rag),
                    "max_tokens": cell_max_tokens,
                    "process_policy": process_policy,
                    "parallel_slots": parallel_slots,
                    **({"external_generation": frozen_external} if cell["backend"] == "codex_app_server" else {}),
                }

            pending_all = [
                cell
                for cell in matrix
                if cell["observation_id"] not in done
                and (not use_dedup or cell["observation_id"] in primary_obs_ids)
                and _match_reusable_raw(
                    cell,
                    cases[(cell["suite_id"], cell["case_id"])],
                    raw_max_tokens if raw_max_tokens is not None and cell["arm_id"] == "raw_model" else registry["max_tokens"],
                )
                is None
            ]
            _ensure_llama_server_for_matrix(pending_all)

            for trial_id in sorted({cell["trial_id"] for cell in matrix}):
                ordered = [cell for cell in matrix if cell["trial_id"] == trial_id]
                random.Random(
                    registry["seed"] + int(trial_id.removeprefix("trial-"))
                ).shuffle(ordered)
                execution_queue = (
                    [cell for cell in ordered if cell["observation_id"] in primary_obs_ids]
                    if use_dedup
                    else ordered
                )
                if parallel_slots == 1:
                    for cell in execution_queue:
                        obs_id = cell["observation_id"]
                        if obs_id not in done:
                            case = cases[(cell["suite_id"], cell["case_id"])]
                            verify_prospective_inputs()
                            cell_max_tokens = (
                                raw_max_tokens
                                if raw_max_tokens is not None and cell["arm_id"] == "raw_model"
                                else registry["max_tokens"]
                            )
                            reused_source = _match_reusable_raw(cell, case, cell_max_tokens)
                            if reused_source is not None and reusable_raw_info is not None:
                                projected_raw = _project_reused_raw_observation(
                                    reused_source,
                                    cell=cell,
                                    case=case,
                                    source_info=reusable_raw_info,
                                )
                                _record_primary_locked(
                                    cell, case, projected_raw, trial_id=trial_id, spec_dir=None, reused_raw=True
                                )
                                continue
                            remaining = dispatch_remaining()
                            spec = _build_cell_spec(cell, case, trial_id, cell_max_tokens)
                            result = (
                                dispatch(
                                    spec,
                                    timeout=min(
                                        registry["cell_timeout_seconds"], max(0.01, remaining)
                                    ),
                                    extra_env=_env_for_cell(cell),
                                )
                                if remaining > 0
                                else {
                                    "status": "failed",
                                    "error_type": "WholeRunDeadline",
                                    "checks": [
                                        {"id": "within_whole_run_deadline", "passed": False}
                                    ],
                                }
                            )
                            _record_primary_locked(
                                cell,
                                case,
                                result,
                                trial_id=trial_id,
                                spec_dir=Path(spec["directory"]),
                            )
                        else:
                            _project_aliases_locked(obs_id, trial_id)
                else:
                    to_run: list[tuple[dict[str, Any], dict[str, Any], int]] = []
                    for cell in execution_queue:
                        obs_id = cell["observation_id"]
                        if obs_id in done:
                            _project_aliases_locked(obs_id, trial_id)
                            continue
                        case = cases[(cell["suite_id"], cell["case_id"])]
                        cell_max_tokens = (
                            raw_max_tokens
                            if raw_max_tokens is not None and cell["arm_id"] == "raw_model"
                            else registry["max_tokens"]
                        )
                        reused_source = _match_reusable_raw(cell, case, cell_max_tokens)
                        if reused_source is not None and reusable_raw_info is not None:
                            verify_prospective_inputs()
                            projected_raw = _project_reused_raw_observation(
                                reused_source,
                                cell=cell,
                                case=case,
                                source_info=reusable_raw_info,
                            )
                            _record_primary_locked(
                                cell, case, projected_raw, trial_id=trial_id, spec_dir=None, reused_raw=True
                            )
                            continue
                        to_run.append((cell, case, cell_max_tokens))

                    def _run_one(spec: dict[str, Any], timeout: float, env: dict[str, str] | None) -> dict[str, Any]:
                        return dispatch(spec, timeout=timeout, extra_env=env)

                    pending_iter = iter(to_run)
                    in_flight: dict[Any, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}
                    stop_submitting = False
                    pending_exc: BaseException | None = None
                    with ThreadPoolExecutor(max_workers=parallel_slots) as executor:
                        try:
                            while True:
                                while not stop_submitting and len(in_flight) < parallel_slots:
                                    try:
                                        cell, case, cell_max_tokens = next(pending_iter)
                                    except StopIteration:
                                        stop_submitting = True
                                        break
                                    verify_prospective_inputs()
                                    remaining = dispatch_remaining()
                                    spec = _build_cell_spec(cell, case, trial_id, cell_max_tokens)
                                    if remaining <= 0:
                                        with ledger_lock:
                                            _record_primary_locked(
                                                cell,
                                                case,
                                                {
                                                    "status": "failed",
                                                    "error_type": "WholeRunDeadline",
                                                    "checks": [
                                                        {"id": "within_whole_run_deadline", "passed": False}
                                                    ],
                                                },
                                                trial_id=trial_id,
                                                spec_dir=Path(spec["directory"]),
                                            )
                                        continue
                                    cell_timeout = min(registry["cell_timeout_seconds"], max(0.01, remaining))
                                    fut = executor.submit(_run_one, spec, cell_timeout, _env_for_cell(cell))
                                    in_flight[fut] = (cell, case, spec)
                                if not in_flight:
                                    break
                                completed_futs, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                                for fut in completed_futs:
                                    cell, case, spec = in_flight.pop(fut)
                                    result = fut.result()
                                    with ledger_lock:
                                        _record_primary_locked(
                                            cell,
                                            case,
                                            result,
                                            trial_id=trial_id,
                                            spec_dir=Path(spec["directory"]),
                                        )
                        except BaseException as exc:
                            pending_exc = exc
                            stop_submitting = True
                            for fut in list(in_flight):
                                fut.cancel()
                            if in_flight:
                                wait(in_flight.keys())
                        if pending_exc is not None:
                            raise pending_exc
            verify_prospective_inputs()
        except _PolicyStop as exc:
            stopped = {"reason": exc.reason, "detail": exc.detail}
        except (KeyboardInterrupt, ValueError) as exc:
            if not stop_policy:
                raise
            stopped = {"reason": "owner_cancelled" if isinstance(exc, KeyboardInterrupt) else "input_binding_drift",
                       "detail": str(exc)}
        finally:
            if worker_pool is not None:
                worker_pool.close()
            if llama_manager is not None:
                try:
                    llama_manager.stop()
                except Exception:
                    pass
            if receipt_tempdir is not None:
                try:
                    receipt_tempdir.cleanup()
                except Exception:
                    pass
        if stop_policy:
            # Empty ledgers are evidence of zero attempts, not fabricated failures.
            for path in (components_path, observations_path):
                if not path.exists():
                    with path.open("xb") as handle:
                        handle.flush()
                        os.fsync(handle.fileno())
        report = summarize(
            plan, rows, components, environment=plan["environment"], reviews=reviews
        )
        report["plan_sha256"] = plan_sha256
        try:
            report["source_stable"] = (
                source_identity()["source_sha256"] == plan["source"]["source_sha256"]
                and controlled_inputs(registry) == plan["auxiliary_inputs"]
                and digest(load_effective_registry(registry_path, model_config_path=model_config_path)) == plan["registry_sha256"]
            )
        except (OSError, TypeError, ValueError, KeyError):
            if "final_inventory" not in plan:
                raise
            report["source_stable"] = False
        if not report["source_stable"]:
            report["status"] = "blocked"
            report["failures"]["source_drift"] = True
        if profile == "smoke":
            report["status"] = (
                "smoke_complete"
                if report["status"] == "engineering_pass"
                else "blocked"
            )
        if reference is not None:
            report["comparison"] = compare(
                reference, report, registry["comparison_policy"]
            )
            if report["comparison"]["status"] != "pass":
                report["status"] = "blocked"
        if stop_policy:
            if deadline - time.monotonic() <= 0:
                stopped = stopped or {"reason": "finalization_deadline", "detail": None}
            try:
                capacity = _capacity(output_dir, stop_policy, dispatch=False)
            except _PolicyStop as exc:
                stopped = stopped or {"reason": exc.reason, "detail": exc.detail}
                capacity = None
            report["bounded_execution"] = {
                "schema_version": "open_agronomy_agent.bounded_execution.v1",
                "status": "terminal_stopped" if stopped else "awaiting_closeout",
                "closeout_status": "unknown_until_bound_receipt",
                "disposition": "terminal_immutable",
                "stop": stopped, "policy_sha256": stop_input["sha256"], "clock": clock,
                "attempted_components": len(components), "attempted_observations": len(rows),
                "remaining_components": [kind for kind in plan["required_components"] if kind not in {r["component"] for r in components}],
                "remaining_observation_ids": [cell["observation_id"] for cell in plan["matrix"] if cell["observation_id"] not in {r["observation_id"] for r in rows}],
                "capacity_before_closeout": capacity,
                "finalization_reserve_seconds": stop_policy["finalization_reserve_seconds"],
                "clock_scope": "entry preparation, validation, dispatch, process cleanup and finalization reserve",
                "capacity_scope": "OS per-file child cap; allocated-entry/free-space polling, not an atomic aggregate filesystem quota",
                "cloud_lease_provisioning_cleanup_bounded": False,
                "model_domain_qualification_granted": False,
            }
            observed_ids = {row["observation_id"] for row in rows}
            remaining_matrix = []
            dispatched_ids = set(observed_ids)
            for cell in plan["matrix"]:
                if cell["observation_id"] in observed_ids:
                    continue
                directory = output_dir / "cells" / cell["observation_id"]
                marker = directory / "child-dispatch.json"
                disposition = "attempted_unledgered" if marker.is_file() else "prepared_dispatch_unknown" if directory.exists() else "unstarted"
                if marker.is_file():
                    dispatched_ids.add(cell["observation_id"])
                remaining_matrix.append({"observation_id": cell["observation_id"], "disposition": disposition})
            report["bounded_execution"]["remaining_matrix"] = remaining_matrix
            report["bounded_execution"]["ledgered_observations"] = len(rows)
            report["bounded_execution"]["attempted_observations"] = len(dispatched_ids)
            if stopped:
                report["status"] = "blocked"
                report["failures"]["bounded_execution_stop"] = stopped
            # Validate all final payloads and their retained manifest before any
            # terminal report is published. Interrupted publication stays refused.
            payloads = {"report.json": report, "public-summary.json": public_projection(report)}
            encoded = {name: (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
                       for name, value in payloads.items()}
            retained = retention_manifest(output_dir)
            future_files = {**retained["files"], **{name: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} for name, raw in encoded.items()}}
            future_manifest = {**retained, "files": future_files, "files_sha256": digest(future_files),
                               "total_bytes": sum(value["bytes"] for value in future_files.values())}
            manifest_raw = (json.dumps(future_manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
            payload_bytes = [len(raw) for raw in encoded.values()] + [len(manifest_raw)]
            # Charge rounded allocated entries, not only serialized bytes.
            closeout_charge = sum(((size + 4095) // 4096) * 4096 for size in payload_bytes) + 12288
            current_allocated = sum(path.stat().st_blocks * 512 for path in output_dir.rglob("*") if path.is_file() and not path.is_symlink())
            free = os.statvfs(output_dir).f_bavail * os.statvfs(output_dir).f_frsize
            if (closeout_charge > stop_policy["finalization_reserve_bytes"]
                    or max(payload_bytes) > stop_policy["file_hardcap_bytes"]
                    or current_allocated + closeout_charge > stop_policy["retention_budget_bytes"]
                    or free - closeout_charge < stop_policy["minimum_free_bytes"]):
                raise ValueError("insufficient assigned finalization capacity; retained attempt is incomplete")
        else:
            report["bounded_execution"] = {"status": "legacy_unqualified", "bounded_qualification": False}
        write_new_json(output_dir / "report.json", report)
        write_new_json(output_dir / "public-summary.json", public_projection(report))
        write_new_json(output_dir / "retention.json", retention_manifest(output_dir))
        verify_retention(output_dir)
        if stop_policy:
            observed_remaining = deadline - time.monotonic()
            closeout = {"schema_version": "open_agronomy_agent.bounded_closeout.v1",
                "plan_sha256": plan_sha256, "policy_sha256": stop_input["sha256"],
                "report_sha256": file_digest(output_dir / "report.json"),
                "retention_sha256": file_digest(output_dir / "retention.json"),
                "clock_sha256": file_digest(clock_path),
                "status": "complete_within_deadline" if observed_remaining >= 0 else "late_blocked",
                "observed_remaining_seconds": observed_remaining,
                "scope": "all preparation, artifact writes/fsync, retained hashing and verification before this receipt; receipt persistence checked afterward"}
            closeout["record_sha256"] = digest(closeout)
            write_new_json(output_dir / "closeout.json", closeout)
            if time.monotonic() > deadline and closeout["status"] == "complete_within_deadline":
                failed = {"schema_version": "open_agronomy_agent.closeout_failure.v1",
                          "closeout_sha256": file_digest(output_dir / "closeout.json"),
                          "reason": "deadline_during_closeout_persistence"}
                failed["record_sha256"] = digest(failed)
                write_new_json(output_dir / "closeout-failure.json", failed)
            final_report = _load_retained_report(output_dir, terminal_seal_required=False)
            if time.monotonic() > deadline and closeout["status"] == "complete_within_deadline" and not (output_dir / "closeout-failure.json").exists():
                failed = {"schema_version": "open_agronomy_agent.closeout_failure.v1",
                          "closeout_sha256": file_digest(output_dir / "closeout.json"),
                          "reason": "deadline_during_final_report_verification"}
                failed["record_sha256"] = digest(failed)
                write_new_json(output_dir / "closeout-failure.json", failed)
                final_report["status"] = "blocked"
                final_report["bounded_execution"].update(status="terminal_stopped", closeout_status="late_blocked",
                    stop=final_report["bounded_execution"].get("stop") or {"reason": "finalization_deadline", "detail": None})
                final_report["failures"]["bounded_execution_stop"] = final_report["bounded_execution"]["stop"]
            remaining = deadline - time.monotonic()
            terminal = {"schema_version": "open_agronomy_agent.terminal_closeout.v1",
                        **{key: closeout[key] for key in ("plan_sha256", "policy_sha256", "report_sha256", "retention_sha256", "clock_sha256")},
                        "closeout_sha256": file_digest(output_dir / "closeout.json"),
                        "failure_sha256": file_digest(output_dir / "closeout-failure.json") if (output_dir / "closeout-failure.json").is_file() else None,
                        "observed_remaining_seconds": remaining,
                        "status": "late_blocked" if remaining < 0 or final_report["bounded_execution"]["closeout_status"] == "late_blocked" else "complete_within_deadline",
                        "scope": "final disposition after artifact, closeout persistence and final read verification; terminal seal persistence is the final durability marker"}
            terminal["record_sha256"] = digest(terminal)
            write_new_json(output_dir / "terminal-closeout.json", terminal)
            if terminal["status"] == "late_blocked":
                final_report["status"] = "blocked"
                final_report["bounded_execution"].update(status="terminal_stopped", closeout_status="late_blocked",
                    stop=final_report["bounded_execution"].get("stop") or {"reason": "finalization_deadline", "detail": None})
                final_report["failures"]["bounded_execution_stop"] = final_report["bounded_execution"]["stop"]
            final_report["bounded_execution"]["terminal_seal"] = terminal
            final_report["bounded_execution"]["terminal_seal_sha256"] = file_digest(output_dir / "terminal-closeout.json")
            return final_report
        return report
