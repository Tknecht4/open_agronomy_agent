"""Compile and account for the required question bank in a final evaluation."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

CATALOG_SCHEMA = "open_agronomy_agent.final_evaluation_catalog.v1"
CATALOG_PATH = Path("configs/final_evaluation_suite_v1.json")
FINAL_SUITE_ID = "open_agronomy_final_evaluation_v1"
DEDUPLICATION_SCHEMA = "open_agronomy_agent.execution_deduplication.v1"
CASE_FORMATS = {"scenario", "legacy_domain", "prepared_question"}
COMPONENT_INPUTS = {
    "field_data": "data/eval/field_data_pilot_v1/gold_cases.jsonl",
    "retrieval": "data/eval/offline_corpus_retrieval.jsonl",
}


def final_registry(catalog: Mapping[str, Any], *, root: Path) -> dict[str, Any]:
    from agronomy_agent.release_evaluation import checked_path, strict_json

    if catalog.get("suite_id") != FINAL_SUITE_ID:
        raise ValueError("invalid final evaluation suite identity")
    entries = catalog["entries"]
    by_id = {entry["id"]: entry for entry in entries}
    paths = {entry["path"] for entry in entries}
    if len(entries) != len(by_id) or len(entries) != len(paths):
        raise ValueError("final evaluation catalog requires unique suite IDs and paths")
    discovered = {
        path.relative_to(root).as_posix() for path in (root / "data/eval").rglob("*.jsonl")
    }
    uncataloged = discovered - paths
    if uncataloged:
        raise ValueError(f"final evaluation inputs lack a catalog entry: {sorted(uncataloged)}")

    inventory = []
    suites = []
    rows_by_suite = {}
    for entry in entries:
        suite_id, path, execution = (entry[key] for key in ("id", "path", "execution"))
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", suite_id):
            raise ValueError("invalid final evaluation catalog entry ID")
        if not path.startswith(("data/eval/", "outputs/")):
            raise ValueError(f"invalid final evaluation input location: {suite_id}")
        if path.startswith("outputs/") and not entry.get("sha256"):
            raise ValueError(f"retained final evaluation input requires a SHA-256 pin: {suite_id}")
        raw = checked_path(root, path).read_bytes()
        actual_hash = hashlib.sha256(raw).hexdigest()
        if entry.get("sha256", actual_hash) != actual_hash:
            raise ValueError(f"final evaluation input hash changed: {suite_id}")
        rows = [strict_json(line) for line in raw.splitlines() if line.strip()]
        if type(entry["rows"]) is not int or not rows or len(rows) != entry["rows"]:
            raise ValueError(f"final evaluation input row count changed: {suite_id}")
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"final evaluation input must contain JSON objects: {suite_id}")
        rows_by_suite[suite_id] = rows
        inventory.append({**entry, "sha256": actual_hash})
        if execution in CASE_FORMATS:
            suites.append({
                "id": suite_id,
                "path": path,
                "format": execution,
                "profiles": ["baseline", "release"],
                "exposure": "exposed_development",
                "required": True,
            })
        elif execution in COMPONENT_INPUTS:
            if path != COMPONENT_INPUTS[execution]:
                raise ValueError(f"final evaluation component input mismatch: {suite_id}")
            if execution == "retrieval":
                blocked = sorted(row["case_id"] for row in rows if row["case_status"] != "active")
                if blocked != entry.get("expected_blocked_case_ids", []):
                    raise ValueError(f"final evaluation retrieval dispositions changed: {suite_id}")
        elif execution != "source_copy":
            raise ValueError(f"unknown final evaluation execution path: {execution}")

    for entry in inventory:
        if entry["execution"] != "source_copy":
            continue
        target = entry["covered_by"]
        if by_id[target]["execution"] not in CASE_FORMATS:
            raise ValueError("a final evaluation source copy must map to an executable suite")

        def question_references(suite_id: str) -> Counter:
            return Counter(
                (row["question"], row["reference_answer"]) for row in rows_by_suite[suite_id]
            )

        if question_references(entry["id"]) != question_references(target):
            raise ValueError(f"final evaluation source copy differs: {entry['id']}")

    registry = json.loads(checked_path(root, "configs/release_evaluation_v1.json").read_bytes())
    return {
        **registry,
        "suite_id": FINAL_SUITE_ID,
        "suites": suites,
        "arms": ["raw_model", "production_full"],
        "whole_run_timeout_seconds": catalog["whole_run_timeout_seconds"],
        "final_inventory": inventory,
        "historical_numeric_diagnostics": catalog.get("historical_numeric_diagnostics", []),
    }


def validate_historical_numeric_diagnostics(
    bindings: Sequence[Mapping[str, Any]], cases: Sequence[Mapping[str, Any]]
) -> None:
    cases_by_id = {(case["suite_id"], case["case_id"]): case for case in cases}
    seen = set()
    for binding in bindings:
        key = binding["suite_id"], binding["case_id"]
        case = cases_by_id.get(key)
        checks = binding["check_ids"]
        if (
            key in seen
            or case is None
            or case["case_sha256"] != binding["case_sha256"]
            or "numeric_tolerance" not in {
                case.get("scoring_method"), (case.get("scoring") or {}).get("method")
            }
            or not isinstance(checks, list)
            or len(checks) != len(set(checks))
            or set(checks) - {"independent_numeric_contract", "tool_status"}
            or "independent_numeric_contract" not in checks
            or ("tool_status" in checks and "tool_status" not in case.get("assertions", {}))
            or binding.get("reason") != "seed_survival_basis_unspecified"
        ):
            raise ValueError(f"invalid historical final-suite numeric diagnostic: {key}")
        seen.add(key)


def historical_numeric_diagnostic(
    plan: Mapping[str, Any], cell: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    if "final_inventory" not in plan:
        return None
    return next((
        binding for binding in plan.get("historical_numeric_diagnostics", [])
        if all(cell.get(key) == binding[key] for key in ("suite_id", "case_id", "case_sha256"))
    ), None)


def normalized_worker_case_hash(case: Mapping[str, Any]) -> str:
    """Hash ONLY the exact execution inputs seen by the model/product pipeline.

    Two cases share a hash ONLY when their user prompt/turn history,
    field_context, and synthetic_fault parameters are 100% byte-for-byte
    identical after canonical JSON serialization. Controller-only gold and
    suite/case labels never enter this hash.
    """
    from agronomy_agent.release_evaluation import digest, worker_case

    wc = worker_case(case)
    if "question" in wc:
        turns = [wc["question"]]
    else:
        turns = [
            item["content"] if isinstance(item, Mapping) else item
            for item in wc["turns"]
        ]
    payload = {
        "turns": turns,
        "field_context": wc.get("field_context") or {},
        "synthetic_fault": wc.get("synthetic_fault"),
    }
    return digest(payload)


def canonical_execution_key(
    cell: Mapping[str, Any],
    case: Mapping[str, Any],
    *,
    max_tokens: int | None = None,
) -> str:
    """Canonical execution key (arm_id, trial_index, backend, max_tokens, worker_case_hash)."""
    from agronomy_agent.release_evaluation import digest

    trial_id = str(cell["trial_id"])
    trial_index: int | str = (
        int(trial_id.removeprefix("trial-"))
        if trial_id.startswith("trial-") and trial_id.removeprefix("trial-").isdigit()
        else trial_id
    )
    return digest(
        {
            "arm_id": cell["arm_id"],
            "trial_index": trial_index,
            "backend": cell["backend"],
            "max_tokens": max_tokens,
            "normalized_worker_case_hash": normalized_worker_case_hash(case),
        }
    )


def build_execution_deduplication_plan(
    plan: Mapping[str, Any],
    *,
    max_tokens_by_arm: Mapping[str, int] | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    """Deterministically group byte-identical model executions across logical suites.

    Each unique `(arm_id, trial_index, backend, max_tokens, normalized_worker_case_hash)`
    executes once under its canonical primary observation; every logical alias
    observation receives an exact projected immutable record tagged with
    `deduplicated_from_case_id` and `canonical_execution_key`.
    """
    cases = {(case["suite_id"], case["case_id"]): case for case in plan["cases"]}
    default_max_tokens = (plan.get("sampling") or {}).get("max_tokens")
    token_map = dict(max_tokens_by_arm or {})

    case_hashes = [normalized_worker_case_hash(case) for case in plan["cases"]]
    gross_case_rows = len(case_hashes)
    unique_case_payloads = len(set(case_hashes))
    deduplicated_case_rows = gross_case_rows - unique_case_payloads

    key_by_obs_id: dict[str, str] = {}
    primary_by_key: dict[str, Mapping[str, Any]] = {}
    aliases_by_primary_id: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    aliases_by_suite: Counter[str] = Counter()

    for cell in plan["matrix"]:
        case = cases[(cell["suite_id"], cell["case_id"])]
        eff_max_tokens = token_map.get(cell["arm_id"], default_max_tokens)
        exec_key = canonical_execution_key(cell, case, max_tokens=eff_max_tokens)
        obs_id = cell["observation_id"]
        key_by_obs_id[obs_id] = exec_key
        if not enabled or exec_key not in primary_by_key:
            if exec_key not in primary_by_key:
                primary_by_key[exec_key] = cell
        else:
            primary_id = primary_by_key[exec_key]["observation_id"]
            aliases_by_primary_id[primary_id].append(cell)
            aliases_by_suite[cell["suite_id"]] += 1

    gross_model_rows = len(plan["matrix"])
    unique_model_executions = len(primary_by_key) if enabled else gross_model_rows
    deduplicated_alias_rows = gross_model_rows - unique_model_executions
    estimated_gpu_savings_pct = (
        round((deduplicated_alias_rows / gross_model_rows) * 100.0, 2)
        if gross_model_rows
        else 0.0
    )

    return {
        "summary": {
            "schema_version": DEDUPLICATION_SCHEMA,
            "enabled": bool(enabled),
            "key_contract": "(arm_id, trial_index, backend, max_tokens, normalized_worker_case_hash)",
            "gross_model_rows": gross_model_rows,
            "unique_model_executions": unique_model_executions,
            "deduplicated_alias_rows": deduplicated_alias_rows,
            "estimated_gpu_savings_pct": estimated_gpu_savings_pct,
            "gross_case_rows": gross_case_rows,
            "unique_case_payloads": unique_case_payloads,
            "deduplicated_case_rows": deduplicated_case_rows,
            "aliases_by_suite": dict(sorted(aliases_by_suite.items())),
        },
        "key_by_observation_id": key_by_obs_id,
        "primary_by_key": primary_by_key,
        "aliases_by_primary_id": dict(aliases_by_primary_id),
    }


def project_deduplicated_observation(
    primary_record: Mapping[str, Any],
    *,
    alias_cell: Mapping[str, Any],
    alias_case: Mapping[str, Any],
    execution_key: str,
    plan: Mapping[str, Any],
    comparison_cohort: str | None = None,
) -> dict[str, Any]:
    """Project an immutable primary execution into an identical logical alias cell."""
    from agronomy_agent.benchmark_arms import execution_arm
    from agronomy_agent.execution_core import stable_sha256
    from agronomy_agent.release_eval_executor import _checks, _selected_assertions
    from agronomy_agent.release_evaluation import (
        digest,
        planned_analysis_condition,
        validate_task_exposure,
        worker_case,
    )

    skip_keys = {
        "plan_sha256",
        "record_sha256",
        "independent_score",
        "lexical_diagnostic",
        "checks",
        "failed_checks",
        "unknown",
        "assertion_scope",
        "planned_input_binding",
        "worker_input_binding",
        "result_sha256",
        "deduplicated_from_case_id",
        "deduplicated_from_suite_id",
        "deduplicated_from_observation_id",
        "deduplication_role",
        "canonical_execution_key",
    }
    projected: dict[str, Any] = {
        key: deepcopy(value)
        for key, value in primary_record.items()
        if key not in skip_keys
    }

    # Re-bind cell identity fields for this logical suite slice.
    projected.update(
        {
            key: value
            for key, value in alias_cell.items()
            if key not in {"comparison_cohort", "task_input_sha256", "task_input_status"}
        }
    )
    projected["review_required"] = alias_case["review_required"]

    # Re-bind task_exposure worker_case_sha256 for this alias case if present.
    exposure_binding = None
    if isinstance(projected.get("task_exposure"), Mapping):
        exposure = {
            k: v
            for k, v in projected["task_exposure"].items()
            if k != "receipt_sha256"
        }
        exposure["worker_case_sha256"] = digest(worker_case(alias_case))
        exposure["receipt_sha256"] = digest(exposure)
        projected["task_exposure"] = exposure

    if "controller_inputs" in plan or "bounded_stop_policy" in plan:
        projected["planned_input_binding"] = {
            key: alias_cell.get(key)
            for key in ("comparison_cohort", "task_input_sha256", "task_input_status")
        }
        projected["planned_input_binding"]["source_case_sha256"] = alias_cell["case_sha256"]
        projected["planned_input_binding"]["worker_case_sha256"] = digest(worker_case(alias_case))
        if isinstance(primary_record.get("worker_input_binding"), Mapping):
            projected["worker_input_binding"] = deepcopy(dict(primary_record["worker_input_binding"]))
        if "controller_inputs" in plan and projected.get("task_exposure") is not None:
            exposure_binding = validate_task_exposure(
                alias_case, alias_cell["arm_id"], projected["task_exposure"]
            )
            projected.update(
                task_input_sha256=exposure_binding["task_input_sha256"],
                comparison_cohort=(
                    comparison_cohort
                    if exposure_binding["task_input_sha256"] is not None
                    else None
                ),
                task_input_status=exposure_binding["status"],
            )
        if projected.get("runtime_input_binding_status") == "verified_worker_config_bytes":
            projected["analysis_condition"] = planned_analysis_condition(plan, alias_cell)

    # Re-evaluate mechanical checks and assertion scope for the alias case.
    turns = projected.get("turns") or []
    selected_assertions, assertion_scope = _selected_assertions(
        alias_case, alias_cell["arm_id"]
    )
    projected["assertion_scope"] = assertion_scope
    alias_receipt = projected.get("field_alias_receipt") or {"conflicts": []}
    backend_calls = projected.get("backend_calls") or []
    checks, unknown = _checks(
        {
            **alias_case,
            "assertions": selected_assertions,
            "_backend_calls": backend_calls,
            "_requested_backend": alias_cell["backend"],
        },
        turns,
        execution_arm(alias_cell["arm_id"]),
        alias_receipt,
    )
    # Preserve non-case-specific execution failure checks (e.g., child_completion / deadline).
    for primary_check in primary_record.get("checks") or []:
        cid = primary_check.get("id")
        if cid in {"child_completion", "within_whole_run_deadline", "cell_execution", "cell_store_close", "fresh_cell_directory"}:
            checks.append(deepcopy(primary_check))
    projected["checks"] = checks
    projected["unknown"] = unknown

    answer = str(turns[-1].get("answer") or "") if turns else ""
    projected["answer_sha256"] = digest(answer) if turns else None
    if (
        alias_case.get("scoring_method") == "numeric_tolerance"
        or (alias_case.get("scoring") or {}).get("method") == "numeric_tolerance"
    ):
        from agronomy_agent.evals import score_item_numeric

        projected["independent_score"] = score_item_numeric(
            answer,
            alias_case if alias_case.get("scoring_method") else alias_case["scoring"],
        )
        if alias_cell["arm_id"] == "production_full":
            projected["checks"].append(
                {
                    "id": "independent_numeric_contract",
                    "passed": projected["independent_score"]["score"] == 100.0,
                    "detail": projected["independent_score"],
                }
            )
    elif (
        alias_case.get("required_patterns")
        or alias_case.get("forbidden_patterns")
        or alias_case.get("ask_for_patterns")
    ):
        from agronomy_agent.evals import score_item_agribench_proxy

        projected["lexical_diagnostic"] = score_item_agribench_proxy(answer, alias_case)

    projected["failed_checks"] = [
        row for row in projected["checks"] if row.get("passed") is False
    ]
    projected["deduplicated_from_case_id"] = primary_record["case_id"]
    projected["deduplicated_from_suite_id"] = primary_record["suite_id"]
    projected["deduplicated_from_observation_id"] = primary_record["observation_id"]
    projected["canonical_execution_key"] = execution_key
    projected["deduplication_role"] = "projected_alias"
    projected["result_sha256"] = stable_sha256(projected)
    return projected


def final_coverage(
    inventory: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    components: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Report coverage against the entire catalog, including non-model components."""
    counts = defaultdict(Counter)
    case_ids = defaultdict(set)
    dedup_aliases = Counter()
    for row in observations:
        suite = counts[row["suite_id"]]
        suite["planned"] += 1
        suite[row["status"]] += 1
        case_ids[row["suite_id"]].add(row["case_id"])
        if row.get("deduplicated_from_case_id") is not None:
            dedup_aliases[row["suite_id"]] += 1
    component_by_id = {row["component"]: row for row in components}
    results = {}
    for entry in inventory:
        suite_id, execution = entry["id"], entry["execution"]
        result = {"execution": execution, "case_rows": entry["rows"]}
        if execution in CASE_FORMATS:
            suite = counts[suite_id]
            result.update(
                planned_observations=suite["planned"],
                completed_observations=suite["completed"],
                missing_observations=suite["missing"],
                failed_observations=suite["planned"] - suite["completed"] - suite["missing"],
                complete=len(case_ids[suite_id]) == entry["rows"] and suite["completed"] == suite["planned"],
            )
            if dedup_aliases[suite_id]:
                result["deduplicated_alias_observations"] = dedup_aliases[suite_id]
        elif execution in COMPONENT_INPUTS:
            component = component_by_id.get(execution, {})
            metrics = component.get("metrics", {})
            observed = metrics.get("cases")
            blocked = metrics.get("blocked_case_ids", [])
            expected_blocked = entry.get("expected_blocked_case_ids", [])
            result.update(
                observed_case_rows=observed,
                blocked_case_ids=blocked,
                complete=(
                    component.get("status") == "pass"
                    and observed == entry["rows"] - len(expected_blocked)
                    and blocked == expected_blocked
                ),
            )
        else:
            result.update(covered_by=entry["covered_by"])
        results[suite_id] = result
    for result in results.values():
        if "covered_by" in result:
            result["complete"] = results[result["covered_by"]]["complete"]
    return {
        "status": "complete" if all(row["complete"] for row in results.values()) else "incomplete",
        "suites": results,
    }
