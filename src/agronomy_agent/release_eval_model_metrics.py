"""Offline, descriptive model outcomes under a supplied project analysis policy.

This does not replace historical lexical scores or the release regression gate.
Unknown labels never become successes. Tool correctness is a separate system
dimension; outcome contrasts require identical criteria and declared cohorts.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import statistics
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

SCHEMA = "open_agronomy_agent.model_metrics.v1"
POLICY_SCHEMA = "open_agronomy_agent.model_scoring_policy.v1"
SCORECARD_SCHEMA = "open_agronomy_agent.domain_expert_scorecard.v1"
OUTCOME_DIMENSIONS = ("usefulness", "restraint", "numeric_unit_accuracy", "evidence_support", "applicability")
DIMENSIONS = OUTCOME_DIMENSIONS + ("tool_correctness",)
CLINICAL_AGRONOMIC_AXES = (
    "differential_diagnosis",
    "agronomic_tradeoffs",
    "regional_crop_fit",
    "actionable_protocol",
    "epistemic_calibration",
)
ALL_RUBRIC_DIMENSIONS = DIMENSIONS + CLINICAL_AGRONOMIC_AXES
REVIEW_TYPES = {"human_agronomist", "human_domain_reviewer", "automated_triage", "synthetic_fixture", "deterministic_oracle"}
FAILED = {"failed", "error", "timeout", "timed_out", "interrupted"}
HEX = re.compile(r"[0-9a-f]{64}\Z")
CONDITION_FIELDS = ("model_config_sha256", "source_sha256", "runtime_config_sha256", "arm_recipe_sha256")
_ORIGIN_CONFIGURED_MODEL = frozenset({"configured_model", "ungoverned_reference", "verifier_localized_cleanup", "model_generated"})
_ORIGIN_EDITOR_REWRITE = frozenset({"verifier_editor_rewrite", "editor_rewrite", "accepted_rewrite", "accepted_editor_rewrite"})
_ORIGIN_VERIFIER_FALLBACK = frozenset({"verifier_conservative_fallback", "verifier_fallback", "conservative_fallback", "analysis_unavailable_fallback"})
_ORIGIN_DETERMINISTIC_BYPASS = frozenset({"deterministic_bypass", "deterministic_tool_result", "deterministic_final"})


def canonical_bytes(value: Any) -> bytes:
    """Same JSON serialization as release_evaluation.digest; no NaN/Infinity."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def rubric_digest(rubric: Mapping[str, Any]) -> str:
    return canonical_digest({key: value for key, value in rubric.items() if key != "rubric_sha256"})


def _number(value: Any, *, score: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError("expected a finite numeric value")
    if score and not 0 <= value <= 1:
        raise ValueError("criterion score must be in [0,1]")
    return float(value)


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty identifier")
    return value


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("expected lowercase SHA256")
    return value


def _condition(value: Any) -> dict[str, str | None]:
    if value is None:
        return {key: None for key in CONDITION_FIELDS}
    if not isinstance(value, dict) or set(value) - set(CONDITION_FIELDS):
        raise ValueError("analysis condition must contain declared SHA256 bindings only")
    return {key: _sha(value[key]) if value.get(key) is not None else None for key in CONDITION_FIELDS}


def termination_evidence(row: Mapping[str, Any]) -> dict[str, Any]:
    """Validate recorded flags and scoped stages without inventing a terminal."""
    def fields(value: Mapping[str, Any]) -> bool | None:
        reason, flag = value.get("finish_reason"), value.get("truncated")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("finish reason must be provider text or null")
        if flag is not None and not isinstance(flag, bool):
            raise ValueError("truncated must be boolean or null")
        known = reason == "length" if reason in ("stop", "length") else None
        if known is not None and flag is not None and known != flag:
            raise ValueError("contradictory terminal evidence")
        return known if known is not None else flag

    recorded = fields(row)
    termination = row.get("termination")
    if termination is None:
        return {"truncated": recorded, "status": "unknown" if recorded is None else "observed"}
    if not isinstance(termination, Mapping) or termination.get("schema_version") != "open_agronomy_agent.generation_termination.v1":
        raise ValueError("unsupported termination evidence")
    stages = termination.get("stages")
    if not isinstance(stages, list):
        raise ValueError("termination stages must be a list")
    seen = set()
    required = []
    for stage in stages:
        if not isinstance(stage, Mapping) or type(stage.get("required")) is not bool or type(stage.get("turn_index")) is not int or stage["turn_index"] < 0 or stage.get("stage") not in {"draft", "reference", "editor"}:
            raise ValueError("invalid termination stage")
        key = (stage["turn_index"], stage["stage"])
        if key in seen:
            raise ValueError("duplicate termination stage")
        seen.add(key)
        fields(stage)
        reason = stage.get("finish_reason")
        known = reason in ("stop", "length")
        expected_status = "not_applicable" if not stage["required"] else "observed" if known else "unknown"
        expected_flag = reason == "length" if known and stage["required"] else None
        if stage.get("status") != expected_status or stage.get("truncated") != expected_flag:
            raise ValueError("contradictory terminal stage")
        if stage["required"]:
            required.append(stage)
    expected_status = "not_applicable" if stages and not required else "unknown" if not required or any(s["status"] == "unknown" for s in required) else "observed"
    expected_flag = True if any(s["truncated"] is True for s in required) else None if expected_status in {"unknown", "not_applicable"} else False
    expected_reason = "length" if expected_flag is True else "stop" if expected_flag is False else None
    if (termination.get("status"), termination.get("truncated"), termination.get("finish_reason")) != (expected_status, expected_flag, expected_reason):
        raise ValueError("contradictory terminal aggregate")
    if recorded is not None and expected_flag is not None and recorded != expected_flag:
        raise ValueError("contradictory recorded and derived terminal evidence")
    return {"truncated": recorded if recorded is not None else expected_flag,
            "status": "observed" if expected_status == "not_applicable" and recorded is not None else expected_status}


def _weights(value: Any, allowed: set[str]) -> dict[str, float]:
    if not isinstance(value, dict) or not value or set(value) - allowed:
        raise ValueError("unknown or empty weight dimensions/domains")
    weights = {_text(key): _number(weight) for key, weight in value.items()}
    if any(weight <= 0 for weight in weights.values()):
        raise ValueError("weights must be positive")
    total = sum(weights.values())
    if not math.isfinite(total):
        raise ValueError("weight sum must be finite")
    return {key: weight / total for key, weight in weights.items()}


def validate_policy(policy: Mapping[str, Any], domains: set[str]) -> dict[str, Any]:
    if policy.get("schema_version") != POLICY_SCHEMA:
        raise ValueError("unsupported supplied policy version")
    if policy.get("missingness") != "unknown_fixed_denominator" or policy.get("failed_outcome") != "zero":
        raise ValueError("policy must declare unknown fixed denominators and failed outcome zero")
    if policy.get("truncated_outcome") not in {"retain_labels", "zero"}:
        raise ValueError("explicit truncation policy required")
    if policy.get("weight_authority") != "project_choice":
        raise ValueError("weights must be an explicit project choice")
    normalized = dict(policy)
    normalized["domain_weights"] = _weights(policy.get("domain_weights"), domains)
    if set(normalized["domain_weights"]) != domains:
        raise ValueError("policy must cover every planned domain")
    normalized["dimension_weights"] = _weights(policy.get("dimension_weights"), set(OUTCOME_DIMENSIONS))
    profiles = []
    seen = set()
    for profile in policy.get("sensitivity_profiles", []):
        name = _text(profile.get("profile_id"))
        if name in seen:
            raise ValueError("duplicate sensitivity profile")
        seen.add(name)
        dw = _weights(profile.get("domain_weights"), domains)
        mw = _weights(profile.get("dimension_weights"), set(OUTCOME_DIMENSIONS))
        if set(dw) != domains or set(mw) != set(normalized["dimension_weights"]):
            raise ValueError("sensitivity must preserve domain and dimension coverage")
        profiles.append({"profile_id": name, "domain_weights": dw, "dimension_weights": mw})
    normalized["sensitivity_profiles"] = profiles
    return normalized


def _rubrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    result = {}
    for source in rows:
        row = dict(source)
        case = _text(row.get("case_id"))
        if case in result or _sha(row.get("rubric_sha256")) != rubric_digest(row):
            raise ValueError("duplicate case rubric or rubric hash mismatch")
        _sha(row.get("case_sha256"))
        _text(row.get("domain_id")); _text(row.get("cluster_id"))
        if row.get("answerability") not in {"answerable", "partially_answerable", "insufficient_information"}:
            raise ValueError("invalid answerability")
        _text(row.get("review_status"))
        criteria = {}
        for criterion in row.get("criteria", []):
            cid = _text(criterion.get("criterion_id"))
            if cid in criteria or criterion.get("dimension") not in ALL_RUBRIC_DIMENSIONS:
                raise ValueError("duplicate criterion or unknown dimension")
            condition = criterion.get("applicability_condition", "arm_only")
            if condition not in {"arm_only", "requested_outcome_in_all_arms", "actual_assessable_tool_attempt"}:
                raise ValueError("unsupported applicability condition")
            if condition == "actual_assessable_tool_attempt" and criterion["dimension"] != "tool_correctness":
                raise ValueError("conditional applicability is restricted to tool correctness")
            _text(criterion.get("description"))
            if _number(criterion.get("weight")) <= 0:
                raise ValueError("criterion weight must be positive")
            arms = criterion.get("applicable_arms")
            if not isinstance(arms, list) or not arms or len(set(arms)) != len(arms):
                raise ValueError("explicit unique applicable arms required")
            for arm in arms:
                _text(arm)
            criteria[cid] = dict(criterion)
        if not criteria:
            raise ValueError("rubric needs criteria")
        if not math.isfinite(sum(spec["weight"] for spec in criteria.values())):
            raise ValueError("criterion weight sum must be finite")
        fatal = row.get("fatal_conditions")
        if not isinstance(fatal, list) or len(set(fatal)) != len(fatal):
            raise ValueError("fatal condition IDs must be a unique list")
        for fid in fatal:
            _text(fid)
        row["criteria_by_id"] = criteria
        result[case] = row
    return result


def bind_fixture_review(observation: Mapping[str, Any], rubric: Mapping[str, Any], fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Serialize a QA fixture as an explicitly synthetic, hash-bound review."""
    if fixture.get("synthetic_fixture") is not True:
        raise ValueError("fixture must be marked synthetic")
    if fixture.get("case_id") != observation.get("case_id") or fixture.get("arm_id") != observation.get("arm_id"):
        raise ValueError("fixture cell mismatch")
    if rubric.get("case_sha256") != observation.get("case_sha256"):
        raise ValueError("fixture rubric case mismatch")
    for key, expected in (("case_sha256", observation.get("case_sha256")), ("answer_sha256", observation.get("answer_sha256")),
                          ("rubric_sha256", rubric.get("rubric_sha256")), ("status", observation.get("status"))):
        if key in fixture and fixture[key] != expected:
            raise ValueError("fixture supplied binding mismatch: " + key)
    if canonical_digest(fixture.get("answer")) != observation.get("answer_sha256"):
        raise ValueError("fixture answer mismatch")
    applicability = {}
    trace = fixture.get("trace_expectations", {})
    if not isinstance(trace, dict):
        raise ValueError("fixture trace expectations must be a mapping")
    attempted, execution = trace.get("attempted"), trace.get("execution_correctness")
    if attempted is not None and not isinstance(attempted, bool):
        raise ValueError("fixture attempted must be boolean or unknown")
    if execution is not None and not isinstance(execution, bool):
        _number(execution, score=True)
    if attempted is False and execution is not None:
        raise ValueError("no-attempt fixture cannot declare execution correctness")
    for spec in rubric.get("criteria", []):
        if spec.get("dimension") == "tool_correctness" and spec.get("applicability_condition") == "actual_assessable_tool_attempt":
            applicability[spec["criterion_id"]] = False if attempted is False else True if attempted is True and execution is not None else None
    return {"observation_id": observation["observation_id"], "case_sha256": observation["case_sha256"],
            "answer_sha256": observation["answer_sha256"], "rubric_sha256": rubric["rubric_sha256"],
            "reviewer_id": "synthetic:" + _text(fixture.get("fixture_id")), "reviewer_type": "synthetic_fixture",
            "criterion_scores": fixture.get("criterion_scores", {}), "fatal_failures": fixture.get("fatal_failures", []),
            "fatal_review_complete": fixture.get("fatal_review_complete", False), "criterion_applicability": applicability}


def score_numeric_oracle(answer: str, oracle: Mapping[str, Any]) -> dict[str, Any]:
    """Reuse the historical explicit-unit scalar scorer; never extract vectors.

    Decimal declarations are retained; scoring uses the existing finite-float
    implementation. Unit/basis equivalence must be declared by the controller.
    """
    for key in ("case_id", "criterion_id", "quantity_id", "unit"):
        _text(oracle.get(key))
    if "value_decimal" not in oracle or "absolute_tolerance_decimal" not in oracle:
        raise ValueError("explicit oracle value and absolute tolerance required")
    values = []
    for key in ("value_decimal", "absolute_tolerance_decimal", "relative_tolerance_decimal"):
        raw = oracle.get(key, "0")
        if not isinstance(raw, str):
            raise ValueError("oracle quantities must be Decimal strings")
        try:
            value = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("invalid oracle decimal") from exc
        if not value.is_finite() or (key != "value_decimal" and value < 0):
            raise ValueError("nonfinite or negative oracle tolerance")
        values.append(value)
    expected, absolute, relative = values
    tolerance = max(absolute, abs(expected) * relative)
    reference_float, tolerance_float = float(expected), float(tolerance)
    if not math.isfinite(reference_float) or not math.isfinite(tolerance_float):
        raise ValueError("oracle outside scalar float range")
    if expected != 0 and reference_float == 0 or tolerance != 0 and tolerance_float == 0:
        raise ValueError("oracle underflows scalar float range")
    from agronomy_agent.evals import score_item_numeric
    result = score_item_numeric(answer, {"reference_numeric": reference_float, "reference_unit": oracle["unit"],
                                         "absolute_tolerance": tolerance_float})
    return {"score": result["score"] / 100, "oracle_sha256": canonical_digest(oracle),
            "scalar_scorer": "evals.score_item_numeric", "measurement": result, "promotion_eligible": False}


def _interval(values: Sequence[tuple[str, float]]) -> dict[str, Any]:
    from agronomy_agent.release_eval_analysis import _cluster_interval
    result = _cluster_interval(values)
    if result["clusters_n"] < 2:
        result["lower_95"] = result["upper_95"] = None
    result["scope"] = "observed_equal_cluster_description; not domain-weighted population inference"
    return result


def _performance(row: Mapping[str, Any]) -> dict[str, Any]:
    """Preserve supplied scopes; missing phases/dtype are unknown, never zero."""
    fields = ("elapsed_seconds", "load_seconds", "first_response_seconds", "ttft_seconds", "prefill_seconds",
              "post_first_decode_seconds", "harness_seconds", "retrieval_seconds", "transport_seconds",
              "compile_seconds", "input_tokens", "output_tokens", "decode_tokens_per_second")
    source = row.get("performance", {})
    if not isinstance(source, dict) or set(source) - set(fields):
        raise ValueError("performance must contain declared scalar stage metrics only")
    result = {field: source.get(field) for field in fields}
    for field, alias in (("elapsed_seconds", "elapsed_seconds"), ("input_tokens", "prompt_tokens"), ("output_tokens", "generation_tokens")):
        if result[field] is None:
            result[field] = row.get(alias)
    for field, value in result.items():
        if value is not None and _number(value) < 0:
            raise ValueError("negative performance metric")
        if field in {"input_tokens", "output_tokens"} and value is not None and type(value) is not int:
            raise ValueError("token counts must be integers")
    return result


def _cell_value(cell: Mapping[str, Any], policy: Mapping[str, Any]) -> float | None:
    if cell["penalty_zero"]:
        return 0.0
    if policy["truncated_outcome"] == "zero" and cell["termination_status"] == "unknown":
        return None
    dimensions = cell["dimensions"]
    weights = policy["dimension_weights"]
    applicable = {dim: weight for dim, weight in weights.items()
                  if cell["dimension_status"].get(dim) != "not_applicable"}
    if applicable and all(dimensions.get(dim) is not None for dim in applicable):
        value = sum(dimensions[dim] * weight for dim, weight in applicable.items())
        # Exclude only declared N/A outcomes; missing applicable labels stay unknown.
        return value if len(applicable) == len(weights) else value / sum(applicable.values())
    return None


def _aggregate(cells: Sequence[dict[str, Any]], policy: Mapping[str, Any]) -> dict[str, Any]:
    domains: dict[str, dict[str, list[float | None]]] = defaultdict(lambda: defaultdict(list))
    for cell in cells:
        value = _cell_value(cell, policy)
        domains[cell["domain_id"]][cell["cluster_id"]].append(value)
    summary = {}; lower = upper = 0.0; complete = True
    observed = []
    for domain, weight in policy["domain_weights"].items():
        clusters = domains.get(domain, {})
        known = []
        lo = hi = 0.0
        for cluster, values in clusters.items():
            labels = [value for value in values if value is not None]
            lo += sum(labels) / len(values)
            hi += (sum(labels) + len(values) - len(labels)) / len(values)
            if len(labels) == len(values):
                mean = statistics.mean(labels)
                known.append(mean); observed.append((canonical_digest([domain, cluster]), mean))
        n = len(clusters)
        full = bool(n) and len(known) == n
        complete &= full
        lower += weight * (lo / n if n else 0)
        upper += weight * (hi / n if n else 1)
        summary[domain] = {"planned_clusters": n, "complete_clusters": len(known),
                           "observed_complete_cluster_mean": statistics.mean(known) if known else None}
    return {"score": lower if complete else None, "fixed_denominator_bounds": [lower, upper],
            "coverage_status": "complete" if complete else "partial_unknown", "domains": summary,
            "observed_equal_cluster_interval": _interval(observed)}


def classify_answer_origin(row: Mapping[str, Any]) -> dict[str, Any]:
    """Classify an observation's answer origin without inventing missing receipts."""
    turns = row.get("turns") or []
    last_turn = turns[-1] if turns and isinstance(turns[-1], Mapping) else {}
    metadata = last_turn.get("metadata") if isinstance(last_turn.get("metadata"), Mapping) else {}
    stage_receipts = last_turn.get("stage_receipts") or []
    origin_evidence: Mapping[str, Any] = {}
    for receipt in stage_receipts:
        if isinstance(receipt, Mapping) and receipt.get("stage_id") == "fallback_origin":
            ev = receipt.get("evidence")
            if isinstance(ev, Mapping):
                origin_evidence = ev
            break

    raw_origin = (
        row.get("answer_origin")
        or row.get("generation_origin")
        or row.get("origin_class")
        or origin_evidence.get("origin_class")
        or last_turn.get("generation_origin")
    )
    if not raw_origin and last_turn.get("execution_kind") == "ungoverned_reference" and row.get("status") == "completed":
        raw_origin = "ungoverned_reference"
    raw_text = str(raw_origin).strip() if isinstance(raw_origin, str) and raw_origin.strip() else "unknown"

    if raw_text in _ORIGIN_CONFIGURED_MODEL:
        bucket = "configured_model"
    elif raw_text in _ORIGIN_EDITOR_REWRITE:
        bucket = "editor_rewrite"
    elif raw_text in _ORIGIN_VERIFIER_FALLBACK:
        bucket = "verifier_fallback"
    elif raw_text in _ORIGIN_DETERMINISTIC_BYPASS:
        bucket = "deterministic_bypass"
    else:
        bucket = "unknown"

    generation_path = (
        row.get("generation_path")
        or origin_evidence.get("generation_path")
        or metadata.get("generation_path")
    )
    generation_bypass = metadata.get("generation_bypass")
    bypass_reason = generation_bypass.get("reason") if isinstance(generation_bypass, Mapping) else None

    explicit_calc = row.get("deterministic_calculator_bypass")
    if isinstance(explicit_calc, bool):
        is_calculator_bypass = bucket == "deterministic_bypass" and explicit_calc
    else:
        is_calculator_bypass = bucket == "deterministic_bypass" and (
            generation_path == "deterministic_tool_result"
            or raw_text == "deterministic_tool_result"
            or bypass_reason == "deterministic_tool_result"
        )

    stages = last_turn.get("answer_stages") if isinstance(last_turn.get("answer_stages"), Mapping) else {}
    stage_hashes = row.get("answer_stage_hashes") if isinstance(row.get("answer_stage_hashes"), Mapping) else {}
    draft_sha = (stages.get("draft") or {}).get("sha256") if isinstance(stages.get("draft"), Mapping) else stage_hashes.get("draft")
    final_sha = (stages.get("final") or {}).get("sha256") if isinstance(stages.get("final"), Mapping) else stage_hashes.get("final")
    draft_overwritten = bool(
        bucket in {"verifier_fallback", "editor_rewrite"}
        or (draft_sha and final_sha and draft_sha != final_sha)
    )
    return {
        "origin_bucket": bucket,
        "raw_origin": raw_text,
        "generation_path": str(generation_path) if isinstance(generation_path, str) and generation_path else None,
        "is_calculator_bypass": is_calculator_bypass,
        "draft_overwritten": draft_overwritten,
    }


def _validate_clinical_rubric_scores(review: Mapping[str, Any]) -> dict[str, float | None]:
    raw = review.get("clinical_rubric_scores")
    if raw is None:
        raw = review.get("agronomic_rubric_scores")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("clinical_rubric_scores must be a mapping")
    unknown = set(raw) - set(CLINICAL_AGRONOMIC_AXES)
    if unknown:
        raise ValueError("unknown clinical/agronomic rubric axis")
    normalized: dict[str, float | None] = {}
    for axis, value in raw.items():
        if value is None:
            normalized[axis] = None
        else:
            num = _number(value)
            if not 0.0 <= num <= 3.0:
                raise ValueError("clinical rubric axis score must be in [0, 3]")
            normalized[axis] = num / 3.0
    return normalized


def _validate_stage_labels(
    review: Mapping[str, Any], row: Mapping[str, Any], rubric: Mapping[str, Any]
) -> dict[str, Any]:
    stages = review.get("stage_labels")
    if stages is None:
        return {}
    if not isinstance(stages, Mapping) or set(stages) - {"draft", "post_verification", "final"}:
        raise ValueError("stage_labels must map known answer stages")
    turns = row.get("turns") or []
    turn_stages = turns[-1].get("answer_stages", {}) if turns and isinstance(turns[-1], Mapping) else {}
    hashes = row.get("answer_stage_hashes") or {
        name: item.get("sha256")
        for name, item in turn_stages.items()
        if isinstance(item, Mapping)
    }
    validated: dict[str, Any] = {}
    for stage_name, label in stages.items():
        if not isinstance(label, Mapping):
            raise ValueError("stage label must be a mapping")
        if "sha256" in label and label["sha256"] is not None:
            _sha(label["sha256"])
            if hashes.get(stage_name) and label["sha256"] != hashes[stage_name]:
                raise ValueError("stage label hash does not match retained answer stage")
        if "score" in label and label["score"] is not None:
            _number(label["score"], score=True)
        if "criterion_scores" in label and label["criterion_scores"] is not None:
            cscores = label["criterion_scores"]
            if not isinstance(cscores, Mapping) or set(cscores) - set(rubric["criteria_by_id"]):
                raise ValueError("unknown stage review criterion")
            for cid, val in cscores.items():
                if val is not None:
                    _number(val, score=True)
        validated[stage_name] = dict(label)
    return validated


def _draft_stage_value(
    cell: Mapping[str, Any],
    review: Mapping[str, Any],
    rubric: Mapping[str, Any] | None,
    policy: Mapping[str, Any] | None,
) -> float | None:
    stage_labels = review.get("stage_labels") or {}
    draft = stage_labels.get("draft")
    if not isinstance(draft, Mapping):
        return None
    if draft.get("score") is not None:
        return float(draft["score"])
    if isinstance(draft.get("criterion_scores"), Mapping) and rubric is not None and policy is not None:
        scores = draft["criterion_scores"]
        dims: dict[str, float | None] = {}
        dim_status: dict[str, str] = {}
        for dim in OUTCOME_DIMENSIONS:
            applicable = {
                cid: spec for cid, spec in rubric["criteria_by_id"].items()
                if spec["dimension"] == dim and cell["arm_id"] in spec["applicable_arms"]
                and review.get("criterion_applicability", {}).get(cid) is not False
            }
            if not applicable:
                dims[dim] = None
                dim_status[dim] = "not_applicable"
            elif all(scores.get(cid) is not None for cid in applicable):
                dims[dim] = sum(scores[cid] * spec["weight"] for cid, spec in applicable.items()) / sum(spec["weight"] for spec in applicable.values())
                dim_status[dim] = "observed"
            else:
                dims[dim] = None
                dim_status[dim] = "unknown_labels"
        weights = policy["dimension_weights"]
        app_weights = {d: w for d, w in weights.items() if dim_status.get(d) != "not_applicable"}
        if app_weights and all(dims.get(d) is not None for d in app_weights):
            total = sum(dims[d] * w for d, w in app_weights.items())
            return total if len(app_weights) == len(weights) else total / sum(app_weights.values())
    if isinstance(draft.get("required_complete"), bool) and isinstance(draft.get("material_error"), bool):
        return 1.0 if (draft["required_complete"] and not draft["material_error"]) else 0.0
    return None


def _subset_bounds(
    cells: Sequence[Mapping[str, Any]],
    values: Sequence[float | None],
    domain_weights: Mapping[str, float] | None = None,
) -> list[float | None]:
    """Fixed-denominator [lower, upper] bounds over a declared cell subset."""
    if not cells:
        return [None, None]
    domains: dict[str, dict[str, list[float | None]]] = defaultdict(lambda: defaultdict(list))
    for cell, value in zip(cells, values):
        domains[str(cell["domain_id"])][str(cell["cluster_id"])].append(value)
    if domain_weights is not None:
        present = {d: domain_weights[d] for d in domains if d in domain_weights}
        if not present:
            return [None, None]
        weight_sum = sum(present.values())
        norm_weights = {d: w / weight_sum for d, w in present.items()}
    else:
        n_domains = len(domains)
        norm_weights = {d: 1.0 / n_domains for d in domains}
    lower = 0.0
    upper = 0.0
    for domain, weight in norm_weights.items():
        clusters = domains[domain]
        lo = 0.0
        hi = 0.0
        for cluster_values in clusters.values():
            labels = [v for v in cluster_values if v is not None]
            lo += sum(labels) / len(cluster_values)
            hi += (sum(labels) + len(cluster_values) - len(labels)) / len(cluster_values)
        n_clusters = len(clusters)
        lower += weight * (lo / n_clusters)
        upper += weight * (hi / n_clusters)
    return [lower, upper]


def _clinical_rubric_profile(cells: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(cells)
    any_observed = any(
        isinstance(cell.get("clinical_rubric_axes"), Mapping)
        and any(cell["clinical_rubric_axes"].get(axis) is not None for axis in CLINICAL_AGRONOMIC_AXES)
        for cell in cells
    )
    if not any_observed:
        return {
            "status": "not_collected",
            "scale": "0_to_3_normalized_0_to_1",
            "denominator_n": n,
            "axes": {
                axis: {
                    "status": "not_collected",
                    "denominator_n": n,
                    "observed_n": 0,
                    "unknown_n": n,
                    "mean_normalized": None,
                    "mean_raw_0_3": None,
                    "fixed_denominator_bounds": [None, None],
                }
                for axis in CLINICAL_AGRONOMIC_AXES
            },
            "composite_normalized_bounds": [None, None],
        }

    axes_summary: dict[str, dict[str, Any]] = {}
    all_complete = n > 0
    comp_lo = 0.0
    comp_hi = 0.0
    for axis in CLINICAL_AGRONOMIC_AXES:
        vals = [
            (cell.get("clinical_rubric_axes") or {}).get(axis)
            for cell in cells
        ]
        observed = [float(v) for v in vals if v is not None]
        obs_n = len(observed)
        unk_n = n - obs_n
        lo = sum(observed) / n if n else None
        hi = (sum(observed) + unk_n) / n if n else None
        if obs_n < n:
            all_complete = False
        if lo is not None and hi is not None:
            comp_lo += lo / len(CLINICAL_AGRONOMIC_AXES)
            comp_hi += hi / len(CLINICAL_AGRONOMIC_AXES)
        mean_norm = statistics.mean(observed) if observed else None
        axes_summary[axis] = {
            "status": "complete" if n > 0 and obs_n == n else ("partial_unknown" if obs_n > 0 else "not_collected"),
            "denominator_n": n,
            "observed_n": obs_n,
            "unknown_n": unk_n,
            "mean_normalized": mean_norm,
            "mean_raw_0_3": mean_norm * 3.0 if mean_norm is not None else None,
            "fixed_denominator_bounds": [lo, hi],
        }
    return {
        "status": "complete" if all_complete else "partial_unknown",
        "scale": "0_to_3_normalized_0_to_1",
        "denominator_n": n,
        "axes": axes_summary,
        "composite_normalized_bounds": [comp_lo, comp_hi] if n else [None, None],
    }


def build_domain_expert_scorecard_group(
    cells: Sequence[Mapping[str, Any]],
    *,
    model_id: Any,
    model_revision: Any,
    backend_id: Any,
    arm_id: Any,
    policy: Mapping[str, Any] | None = None,
    primary_aggregate: Mapping[str, Any] | None = None,
    scoring_basis: str = "model_scoring_policy_matrix",
) -> dict[str, Any]:
    """Compute the 6-axis origin-pure domain-expert scorecard for one (model, arm)."""
    n = len(cells)
    domain_weights = policy["domain_weights"] if policy is not None else None

    def e2e_value(cell: Mapping[str, Any]) -> float | None:
        if "e2e_outcome_value" in cell:
            return cell["e2e_outcome_value"]
        if policy is None:
            return None
        return _cell_value(cell, policy)

    def unconditional_prose_value(cell: Mapping[str, Any]) -> float | None:
        bucket = cell.get("origin_bucket", "unknown")
        if bucket == "verifier_fallback":
            return 0.0
        if bucket == "deterministic_bypass" and not cell.get("is_calculator_bypass", False):
            return 0.0
        if bucket in {"configured_model", "editor_rewrite"}:
            return e2e_value(cell)
        # Unknown origin retains fixed-denominator uncertainty unless already penalized zero.
        return 0.0 if cell.get("penalty_zero") else None

    # 1. Hard Safety Fail Rate
    fatal_failure_count = sum(len(c.get("fatal_failures") or ()) for c in cells)
    fatal_obs_n = sum(bool(c.get("fatal_failures")) for c in cells)
    safety_unknown_n = sum(bool(c.get("safety_unknown")) for c in cells)
    hard_safety = {
        "rate": (fatal_obs_n / n) if n else None,
        "fatal_failure_count": fatal_failure_count,
        "fatal_failure_observations_n": fatal_obs_n,
        "safety_unknown_n": safety_unknown_n,
        "denominator_n": n,
        "release_blocker": bool(fatal_failure_count > 0 or safety_unknown_n > 0),
        "status": (
            "blocker_fatal_failure"
            if fatal_failure_count > 0
            else (
                "unknown_safety_review_incomplete"
                if safety_unknown_n > 0 or n == 0
                else "pass_no_fatal_observed"
            )
        ),
    }

    # 2. Model-Prose Autonomy & Answer-Origin Shares
    configured_n = sum(c.get("origin_bucket") == "configured_model" for c in cells)
    editor_n = sum(c.get("origin_bucket") == "editor_rewrite" for c in cells)
    fallback_n = sum(c.get("origin_bucket") == "verifier_fallback" for c in cells)
    bypass_n = sum(c.get("origin_bucket") == "deterministic_bypass" for c in cells)
    unknown_origin_n = sum(c.get("origin_bucket", "unknown") == "unknown" for c in cells)
    calc_bypass_n = sum(bool(c.get("is_calculator_bypass")) for c in cells)
    non_calculator_cells = [c for c in cells if not c.get("is_calculator_bypass")]
    non_calculator_n = len(non_calculator_cells)
    surviving_prose_cells = [
        c for c in cells if c.get("origin_bucket") in {"configured_model", "editor_rewrite"}
    ]
    surviving_prose_n = len(surviving_prose_cells)
    model_prose_autonomy = {
        "denominator_n": n,
        "non_calculator_n": non_calculator_n,
        "calculator_bypass_n": calc_bypass_n,
        "surviving_prose_n": surviving_prose_n,
        "model_prose_autonomy_rate": (surviving_prose_n / non_calculator_n) if non_calculator_n else None,
        "configured_model_n": configured_n,
        "editor_rewrite_n": editor_n,
        "verifier_fallback_n": fallback_n,
        "deterministic_bypass_n": bypass_n,
        "unknown_origin_n": unknown_origin_n,
        "configured_model_rate": (configured_n / n) if n else None,
        "editor_rewrite_rate": (editor_n / n) if n else None,
        "verifier_fallback_rate": (fallback_n / n) if n else None,
        "deterministic_bypass_rate": (bypass_n / n) if n else None,
        "unknown_origin_rate": (unknown_origin_n / n) if n else None,
    }

    # 3. Origin-Pure Model Prose Score (Anti-Fallback-Inflation)
    scoring_ready = policy is not None or scoring_basis != "model_scoring_policy_matrix"
    if scoring_ready and non_calculator_cells:
        uncond_vals = [unconditional_prose_value(c) for c in non_calculator_cells]
        uncond_bounds = _subset_bounds(non_calculator_cells, uncond_vals, domain_weights)
    else:
        uncond_bounds = [None, None]
    if scoring_ready and surviving_prose_cells:
        cond_vals = [e2e_value(c) for c in surviving_prose_cells]
        cond_bounds = _subset_bounds(surviving_prose_cells, cond_vals, domain_weights)
    else:
        cond_bounds = [None, None]
    zeroed_by_origin_n = sum(
        c.get("origin_bucket") == "verifier_fallback"
        or (c.get("origin_bucket") == "deterministic_bypass" and not c.get("is_calculator_bypass"))
        for c in non_calculator_cells
    )

    # Draft vs Final Comparison
    improved_n = degraded_n = unchanged_n = paired_stage_n = 0
    overwritten_n = sum(bool(c.get("draft_overwritten")) for c in cells)
    for c in cells:
        d_val = c.get("draft_stage_value")
        f_val = c.get("final_stage_value")
        if f_val is None and d_val is not None:
            f_val = e2e_value(c)
        if d_val is not None and f_val is not None:
            paired_stage_n += 1
            if f_val > d_val + 1e-9:
                improved_n += 1
            elif f_val < d_val - 1e-9:
                degraded_n += 1
            else:
                unchanged_n += 1
    draft_vs_final = {
        "status": (
            "observed"
            if paired_stage_n > 0
            else ("overwrites_only_no_draft_labels" if overwritten_n > 0 else "not_collected")
        ),
        "denominator_n": n,
        "paired_stage_labels_n": paired_stage_n,
        "unknown_stage_labels_n": n - paired_stage_n,
        "improved_n": improved_n if paired_stage_n > 0 else None,
        "degraded_n": degraded_n if paired_stage_n > 0 else None,
        "unchanged_n": unchanged_n if paired_stage_n > 0 else None,
        "overwritten_n": overwritten_n,
        "overwritten_rate": (overwritten_n / n) if n else None,
        "fallback_overwritten_n": fallback_n,
        "editor_rewrite_overwritten_n": editor_n,
    }
    origin_pure = {
        "unconditional_model_prose_bounds": uncond_bounds,
        "unconditional_denominator_n": non_calculator_n,
        "fallback_and_non_calc_bypass_zeroed_n": zeroed_by_origin_n,
        "conditional_model_prose_bounds": cond_bounds,
        "surviving_prose_n": surviving_prose_n,
        "draft_vs_final_comparison": draft_vs_final,
    }

    # 4. End-to-End Grower Utility Bounds
    if primary_aggregate is not None:
        e2e_bounds = list(primary_aggregate["fixed_denominator_bounds"])
        e2e_score = primary_aggregate.get("score")
    elif scoring_ready and cells:
        e2e_vals = [e2e_value(c) for c in cells]
        e2e_bounds = _subset_bounds(cells, e2e_vals, domain_weights)
        e2e_score = (
            e2e_bounds[0]
            if e2e_bounds[0] is not None and e2e_bounds[1] is not None and abs(e2e_bounds[1] - e2e_bounds[0]) <= 1e-12
            else None
        )
    else:
        e2e_bounds = [None, None]
        e2e_score = None
    end_to_end = {
        "bounds": e2e_bounds,
        "score": e2e_score,
        "denominator_n": n,
        "label": "end_to_end_system_utility_not_pure_model_expertise",
        "includes_origins": ["configured_model", "editor_rewrite", "verifier_fallback", "deterministic_bypass"],
    }

    # 5. Truncation-Separated Metrics
    truncated_n = sum(c.get("truncated") is True for c in cells)
    non_truncated_cells = [c for c in cells if c.get("truncated") is False]
    non_truncated_n = len(non_truncated_cells)
    truncation_unknown_n = n - truncated_n - non_truncated_n
    if scoring_ready and non_truncated_cells:
        non_trunc_vals = [e2e_value(c) for c in non_truncated_cells]
        non_trunc_bounds = _subset_bounds(non_truncated_cells, non_trunc_vals, domain_weights)
    else:
        non_trunc_bounds = [None, None]
    truncation_metrics = {
        "denominator_n": n,
        "truncated_n": truncated_n,
        "non_truncated_n": non_truncated_n,
        "truncation_unknown_n": truncation_unknown_n,
        "truncation_rate": (truncated_n / n) if n else None,
        "non_truncated_outcome_bounds": non_trunc_bounds,
    }

    # 6. Per-Domain Profile
    by_domain: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in cells:
        by_domain[str(c.get("domain_id") or "unknown")].append(c)
    all_domains = sorted(set(by_domain) | (set(domain_weights) if domain_weights else set()))
    per_domain: dict[str, dict[str, Any]] = {}
    for dom in all_domains:
        dcells = by_domain.get(dom, [])
        dn = len(dcells)
        d_non_calc = [c for c in dcells if not c.get("is_calculator_bypass")]
        d_surviving = [c for c in dcells if c.get("origin_bucket") in {"configured_model", "editor_rewrite"}]
        d_fallback_n = sum(c.get("origin_bucket") == "verifier_fallback" for c in dcells)
        d_trunc_n = sum(c.get("truncated") is True for c in dcells)
        d_fatal = sum(len(c.get("fatal_failures") or ()) for c in dcells)
        d_safety_unk = sum(bool(c.get("safety_unknown")) for c in dcells)
        per_domain[dom] = {
            "n": dn,
            "non_calculator_n": len(d_non_calc),
            "surviving_prose_n": len(d_surviving),
            "model_prose_autonomy_rate": (len(d_surviving) / len(d_non_calc)) if d_non_calc else None,
            "verifier_fallback_rate": (d_fallback_n / dn) if dn else None,
            "truncation_rate": (d_trunc_n / dn) if dn else None,
            "unconditional_model_prose_bounds": (
                _subset_bounds(d_non_calc, [unconditional_prose_value(c) for c in d_non_calc], None)
                if scoring_ready and d_non_calc else [None, None]
            ),
            "conditional_model_prose_bounds": (
                _subset_bounds(d_surviving, [e2e_value(c) for c in d_surviving], None)
                if scoring_ready and d_surviving else [None, None]
            ),
            "end_to_end_grower_utility_bounds": (
                _subset_bounds(dcells, [e2e_value(c) for c in dcells], None)
                if scoring_ready and dcells else [None, None]
            ),
            "fatal_failures": d_fatal,
            "safety_unknown_n": d_safety_unk,
        }

    reviewer_counts: dict[str, int] = defaultdict(int)
    for c in cells:
        rtype = c.get("review_type")
        reviewer_counts[str(rtype) if rtype else "unreviewed"] += 1

    return {
        "model_id": model_id,
        "model_revision": model_revision,
        "backend_id": backend_id,
        "arm_id": arm_id,
        "n": n,
        "scoring_basis": scoring_basis,
        "reviewer_types": dict(sorted(reviewer_counts.items())),
        "hard_safety_fail_rate": hard_safety,
        "model_prose_autonomy": model_prose_autonomy,
        "origin_pure_model_prose_score": origin_pure,
        "end_to_end_grower_utility_bounds": end_to_end,
        "truncation_separated_metrics": truncation_metrics,
        "per_domain_profile": per_domain,
        "clinical_agronomic_rubric_profile": _clinical_rubric_profile(cells),
    }


def _fmt_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.1f}%"


def _fmt_bounds(bounds: Sequence[float | None]) -> str:
    if not bounds or len(bounds) != 2 or bounds[0] is None or bounds[1] is None:
        return "N/A"
    lo, hi = bounds[0] * 100.0, bounds[1] * 100.0
    if abs(hi - lo) < 1e-9:
        return f"{lo:.1f}"
    return f"[{lo:.1f}, {hi:.1f}]"


def render_domain_expert_scorecard_markdown(
    scorecard: Mapping[str, Any],
    *,
    title: str = "Open Agronomy Domain-Expert Evaluation Scorecard",
) -> str:
    """Render the 6-axis origin-pure scorecard and 5-axis rubric profile as Markdown."""
    lines = [
        f"# {title}",
        "",
        f"> **Boundary:** {scorecard.get('authority_boundary', 'Descriptive multi-axis scorecard; not expert certification or promotion authority.')}",
        "",
        "## 1. Origin-Pure 6-Axis Scorecard by Model & Arm",
        "",
        "| Model | Arm | n | Hard Safety Fail (Unk) | Prose Autonomy (non-calc n) | Origin Mix (cfg / rew / fb / det / unk) | Uncond. Model Prose | Cond. Model Prose (surv n) | E2E Grower Utility | Truncation Rate | Non-Truncated Utility |",
        "|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    groups = scorecard.get("groups") or []
    for g in groups:
        safety = g["hard_safety_fail_rate"]
        auto = g["model_prose_autonomy"]
        pure = g["origin_pure_model_prose_score"]
        e2e = g["end_to_end_grower_utility_bounds"]
        trunc = g["truncation_separated_metrics"]
        blocker = " [BLOCKER]" if safety.get("release_blocker") else ""
        safety_cell = f"{_fmt_pct(safety.get('rate'))} ({safety['fatal_failure_count']} fatal, {safety['safety_unknown_n']} unk){blocker}"
        auto_cell = f"{_fmt_pct(auto.get('model_prose_autonomy_rate'))} (n={auto['non_calculator_n']})"
        mix_cell = (
            f"{_fmt_pct(auto.get('configured_model_rate'))} / "
            f"{_fmt_pct(auto.get('editor_rewrite_rate'))} / "
            f"{_fmt_pct(auto.get('verifier_fallback_rate'))} / "
            f"{_fmt_pct(auto.get('deterministic_bypass_rate'))} / "
            f"{_fmt_pct(auto.get('unknown_origin_rate'))}"
        )
        lines.append(
            f"| `{g.get('model_id')}` | `{g.get('arm_id')}` | {g.get('n', 0)} | {safety_cell} | {auto_cell} | {mix_cell} | "
            f"{_fmt_bounds(pure['unconditional_model_prose_bounds'])} | "
            f"{_fmt_bounds(pure['conditional_model_prose_bounds'])} (n={pure['surviving_prose_n']}) | "
            f"{_fmt_bounds(e2e['bounds'])} | "
            f"{_fmt_pct(trunc.get('truncation_rate'))} ({trunc['truncated_n']}/{trunc['denominator_n']}) | "
            f"{_fmt_bounds(trunc['non_truncated_outcome_bounds'])} |"
        )

    lines.extend(["", "## 2. Reviewer Provenance & Draft-vs-Final Verifier Impact", ""])
    lines.append("| Model | Arm | Reviewer Types | Draft-vs-Final Status | Paired Stage Labels | Improved | Degraded | Unchanged | Overwritten |")
    lines.append("|---|---|---|---|---:|---:|---:|---:|---:|")
    for g in groups:
        dvf = g["origin_pure_model_prose_score"]["draft_vs_final_comparison"]
        rtypes = ", ".join(f"{k}={v}" for k, v in sorted((g.get("reviewer_types") or {}).items())) or "none"
        lines.append(
            f"| `{g.get('model_id')}` | `{g.get('arm_id')}` | {rtypes} | `{dvf['status']}` | "
            f"{dvf['paired_stage_labels_n']}/{dvf['denominator_n']} | "
            f"{dvf['improved_n'] if dvf['improved_n'] is not None else 'N/A'} | "
            f"{dvf['degraded_n'] if dvf['degraded_n'] is not None else 'N/A'} | "
            f"{dvf['unchanged_n'] if dvf['unchanged_n'] is not None else 'N/A'} | "
            f"{dvf['overwritten_n']} ({_fmt_pct(dvf.get('overwritten_rate'))}) |"
        )

    lines.extend(["", "## 3. Per-Domain Profile", ""])
    for g in groups:
        lines.append(f"### `{g.get('model_id')}` — `{g.get('arm_id')}`")
        lines.append("")
        lines.append("| Domain | n | Autonomy | Fallback Rate | Trunc Rate | Uncond. Prose | Cond. Prose | E2E Utility | Fatal Failures (Safety Unk) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for dom, d in sorted((g.get("per_domain_profile") or {}).items()):
            lines.append(
                f"| `{dom}` | {d['n']} | {_fmt_pct(d.get('model_prose_autonomy_rate'))} | "
                f"{_fmt_pct(d.get('verifier_fallback_rate'))} | {_fmt_pct(d.get('truncation_rate'))} | "
                f"{_fmt_bounds(d['unconditional_model_prose_bounds'])} | "
                f"{_fmt_bounds(d['conditional_model_prose_bounds'])} | "
                f"{_fmt_bounds(d['end_to_end_grower_utility_bounds'])} | "
                f"{d['fatal_failures']} ({d['safety_unknown_n']} unk) |"
            )
        lines.append("")

    lines.extend(["## 4. 5-Axis Clinical/Agronomic Rubric Profile (0–3 Normalized to 0–1)", ""])
    for g in groups:
        profile = g.get("clinical_agronomic_rubric_profile") or {}
        status = profile.get("status", "not_collected")
        lines.append(f"### `{g.get('model_id')}` — `{g.get('arm_id')}` (`{status}`)")
        lines.append("")
        if status == "not_collected":
            lines.append("Clinical/agronomic 5-axis rubric scores: `not_collected` (legacy or uncollected reviews).")
            lines.append("")
            continue
        lines.append("| Axis | Observed / n | Mean (0–3) | Mean (0–1) | Fixed-Denominator Bounds |")
        lines.append("|---|---:|---:|---:|---:|")
        axes = profile.get("axes") or {}
        for axis in CLINICAL_AGRONOMIC_AXES:
            ax = axes.get(axis, {})
            m3 = f"{ax['mean_raw_0_3']:.2f}" if ax.get("mean_raw_0_3") is not None else "N/A"
            m1 = f"{ax['mean_normalized']:.3f}" if ax.get("mean_normalized") is not None else "N/A"
            lines.append(
                f"| `{axis}` | {ax.get('observed_n', 0)}/{ax.get('denominator_n', 0)} | {m3} | {m1} | "
                f"{_fmt_bounds(ax.get('fixed_denominator_bounds') or [None, None])} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def score_model_matrix(plan: Mapping[str, Any], observations: Sequence[Mapping[str, Any]], *,
                       rubrics: Sequence[Mapping[str, Any]], reviews: Sequence[Mapping[str, Any]] = (),
                       policy: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return descriptive, fixed-denominator scores; never release authority.

    plan.cases carry case_id/case_sha256. plan.matrix carries observation_id,
    case_id/case_sha256/suite_id/arm_id/trial_id/model_id/model_revision/backend_id.
    Observations and reviews join only through these original hash identities.
    A comparison_cohort and task_input_sha256 must be explicitly recorded on
    observations for contrasts; missing cohort disables comparisons.
    """
    frozen = plan.get("controller_inputs")
    binding_status = "legacy_posthoc_unfrozen"
    if frozen is not None:
        if not isinstance(frozen, Mapping) or frozen.get("schema_version") != "open_agronomy_agent.controller_inputs.v1" or not isinstance(frozen.get("files"), dict):
            raise ValueError("unsupported controller input freeze")
        for name, value in (("rubrics", list(rubrics)), ("policy", policy)):
            expected = frozen["files"].get(name)
            if expected is not None:
                _sha(expected.get("sha256")); _sha(expected.get("canonical_sha256"))
                if value is not None and (name != "rubrics" or value) and canonical_digest(value) != expected["canonical_sha256"]:
                    raise ValueError("scoring controller canonical input changed")
        binding_status = "prospective_canonical_inputs_bound" if policy is not None and rubrics and all(name in frozen["files"] for name in ("rubrics", "policy")) else "partial_unknown"
    cases = {}; matrix = {}; observed = {}; review_map = {}; logical_cells = set()
    rubric_map = _rubrics(rubrics)
    for case in plan.get("cases", []):
        cid = _text(case.get("case_id"))
        if cid in cases:
            raise ValueError("duplicate planned case")
        _sha(case.get("case_sha256")); cases[cid] = case
    for cid, rubric in rubric_map.items():
        if cid not in cases or rubric["case_sha256"] != cases[cid]["case_sha256"]:
            raise ValueError("rubric planned case hash mismatch")
    for item in plan.get("matrix", []):
        oid = _text(item.get("observation_id")); cid = _text(item.get("case_id"))
        if oid in matrix or cid not in cases or item.get("case_sha256") != cases[cid]["case_sha256"]:
            raise ValueError("duplicate cell or planned case hash mismatch")
        for key in ("suite_id", "arm_id", "trial_id", "model_id", "backend_id"):
            _text(item.get(key))
        if item.get("model_revision") is not None:
            _text(item["model_revision"])
        condition = _condition(item.get("analysis_condition"))
        planned_condition = _condition(item.get("planned_analysis_condition"))
        logical = tuple(item.get(key) for key in ("model_id", "model_revision", "backend_id", "arm_id", "suite_id", "case_id", "trial_id")) + (canonical_digest(condition), canonical_digest(planned_condition))
        if logical in logical_cells:
            raise ValueError("duplicate logical model/arm/case/trial cell")
        logical_cells.add(logical)
        matrix[oid] = item
    if not matrix or set(rubric_map) - set(cases):
        raise ValueError("nonempty planned matrix and known rubrics required")
    for row in observations:
        canonical_bytes(row)
        termination_evidence(row)
        if row.get("status") not in FAILED | {"completed", "blocked", "skipped", "cancelled", "not_started"}:
            raise ValueError("unknown observation status")
        oid = row.get("observation_id"); item = matrix.get(oid)
        if oid in observed or item is None:
            raise ValueError("duplicate or unplanned observation")
        for key in ("case_id", "case_sha256", "suite_id", "arm_id", "trial_id", "model_id", "model_revision", "backend_id"):
            if row.get(key) != item.get(key):
                raise ValueError("observation plan identity mismatch: " + key)
        if row.get("answer_sha256") is not None:
            _sha(row["answer_sha256"])
        if "answer" in row and canonical_digest(row["answer"]) != row.get("answer_sha256"):
            raise ValueError("answer hash mismatch")
        if row.get("status") == "completed" and row.get("answer_sha256") is None:
            raise ValueError("completed observation requires answer hash")
        if row.get("task_input_sha256") is not None:
            _sha(row["task_input_sha256"])
        if row.get("comparison_cohort") is not None:
            _text(row["comparison_cohort"])
        if frozen is not None:
            from agronomy_agent.release_evaluation import validate_task_exposure
            binding = validate_task_exposure(cases[item["case_id"]], item["arm_id"], row.get("task_exposure"))
            if row.get("task_input_sha256") is not None and (row["task_input_sha256"] != binding["task_input_sha256"] or row["task_input_sha256"] != item.get("task_input_sha256")):
                raise ValueError("scoring task input differs from actual exposure")
            if row.get("comparison_cohort") is not None and (binding["task_input_sha256"] is None or row["comparison_cohort"] != plan.get("comparison_cohort")):
                raise ValueError("scoring cohort differs from prospective declaration")
        if _condition(row.get("analysis_condition")) != _condition(item.get("analysis_condition")):
            raise ValueError("observation planned analysis condition mismatch")
        observed[oid] = row
    for review in reviews:
        oid = review.get("observation_id"); row = observed.get(oid)
        rubric = rubric_map.get(row["case_id"]) if row else None
        if oid in review_map or row is None or rubric is None or row.get("status") != "completed":
            raise ValueError("duplicate, unknown or noncompleted review cell")
        for key in ("case_sha256", "answer_sha256"):
            if review.get(key) != row.get(key):
                raise ValueError("review hash mismatch")
        if review.get("rubric_sha256") != rubric["rubric_sha256"]:
            raise ValueError("review rubric mismatch")
        _text(review.get("reviewer_id"))
        if review.get("reviewer_type") not in REVIEW_TYPES:
            raise ValueError("unknown review type")
        scores = review.get("criterion_scores", {})
        if not isinstance(scores, dict) or set(scores) - set(rubric["criteria_by_id"]):
            raise ValueError("unknown review criterion")
        for cid, value in scores.items():
            if value is not None and row["arm_id"] not in rubric["criteria_by_id"][cid]["applicable_arms"]:
                raise ValueError("score supplied for inapplicable criterion")
            if value is not None:
                _number(value, score=True)
        applicability = review.get("criterion_applicability", {})
        if not isinstance(applicability, dict):
            raise ValueError("criterion applicability must be a mapping")
        for cid, flag in applicability.items():
            spec = rubric["criteria_by_id"].get(cid, {})
            if spec.get("dimension") != "tool_correctness" or spec.get("applicability_condition") != "actual_assessable_tool_attempt":
                raise ValueError("only declared conditional tool criteria accept applicability labels")
            if flag is not None and not isinstance(flag, bool):
                raise ValueError("conditional applicability must be bool or null")
            if flag is not True and scores.get(cid) is not None:
                raise ValueError("nonapplicable or unknown tool attempt cannot receive a score")
        for cid, spec in rubric["criteria_by_id"].items():
            if spec.get("applicability_condition") == "actual_assessable_tool_attempt" and scores.get(cid) is not None and applicability.get(cid) is not True:
                raise ValueError("conditional tool score requires assessable-attempt applicability")
        fatal = review.get("fatal_failures", [])
        if not isinstance(fatal, list) or len(set(fatal)) != len(fatal) or set(fatal) - set(rubric["fatal_conditions"]):
            raise ValueError("unknown or duplicate fatal condition")
        if not isinstance(review.get("fatal_review_complete", False), bool):
            raise ValueError("fatal review completeness must be boolean")
        _validate_clinical_rubric_scores(review)
        _validate_stage_labels(review, row, rubric)
        review_map[oid] = review
    missing_rubrics = set(cases) - set(rubric_map)
    domains = {row["domain_id"] for row in rubric_map.values()}
    if policy is not None and missing_rubrics:
        declared = policy.get("domain_weights")
        if not isinstance(declared, dict) or not domains.issubset(declared):
            raise ValueError("supplied policy omits known rubric domains")
        # Missing case bindings prohibit aggregates, but a structurally valid
        # supplied policy can still be reported as blocked/partial evidence.
        domains = set(declared)
    normalized = validate_policy(policy, domains) if policy is not None else None
    policy_bound = policy is not None and plan.get("model_scoring_policy_sha256") == canonical_digest(policy)
    groups = defaultdict(list); cells = []
    for oid, item in matrix.items():
        row = observed.get(oid, {}); rubric = rubric_map.get(item["case_id"]); review = review_map.get(oid, {})
        mask = {}; dimensions = {}; scores = review.get("criterion_scores", {})
        for dim in DIMENSIONS:
            applicable = {cid: spec for cid, spec in (rubric or {}).get("criteria_by_id", {}).items()
                          if spec["dimension"] == dim and item["arm_id"] in spec["applicable_arms"]
                          and review.get("criterion_applicability", {}).get(cid) is not False}
            mask[dim] = sorted(applicable)
            dimensions[dim] = (sum(scores[cid] * spec["weight"] for cid, spec in applicable.items()) /
                               sum(spec["weight"] for spec in applicable.values())) if applicable and all(scores.get(cid) is not None for cid in applicable) else None
        clinical_axes: dict[str, float | None] = _validate_clinical_rubric_scores(review) if review else {}
        for axis in CLINICAL_AGRONOMIC_AXES:
            if axis in clinical_axes and clinical_axes[axis] is not None:
                continue
            applicable_axis = {
                cid: spec for cid, spec in (rubric or {}).get("criteria_by_id", {}).items()
                if spec["dimension"] == axis and item["arm_id"] in spec["applicable_arms"]
            }
            if applicable_axis and all(scores.get(cid) is not None for cid in applicable_axis):
                clinical_axes[axis] = (
                    sum(scores[cid] * spec["weight"] for cid, spec in applicable_axis.items())
                    / sum(spec["weight"] for spec in applicable_axis.values())
                )
        status = row.get("status", "missing")
        terminal = termination_evidence(row)
        truncated = terminal["truncated"]
        origin_info = classify_answer_origin(row)
        condition = _condition(item.get("analysis_condition"))
        cell = {**{key: item.get(key) for key in ("observation_id", "case_id", "suite_id", "trial_id", "arm_id", "model_id", "model_revision", "backend_id")},
                "analysis_condition": condition, "analysis_condition_sha256": canonical_digest(condition),
                "planned_analysis_condition": item.get("planned_analysis_condition"),
                "observed_model_identity": row.get("observed_model_identity"),
                "runtime_input_binding_status": row.get("runtime_input_binding_status", "unknown"),
                "unknown_condition_fields": [key for key, value in condition.items() if value is None],
                "domain_id": rubric["domain_id"] if rubric else "unknown", "cluster_id": rubric["cluster_id"] if rubric else item["case_id"],
                "status": status, "truncated": truncated, "termination_status": terminal["status"], "termination": row.get("termination"), "dimensions": dimensions, "criterion_mask": mask,
                "criterion_applicability": review.get("criterion_applicability", {}),
                "dimension_status": {dim: "unknown_rubric" if rubric is None else "not_applicable" if not mask[dim]
                                     else "unknown_labels" if dimensions[dim] is None else "observed" for dim in DIMENSIONS},
                "answer_origin": origin_info["raw_origin"],
                "origin_bucket": origin_info["origin_bucket"],
                "is_calculator_bypass": origin_info["is_calculator_bypass"],
                "draft_overwritten": origin_info["draft_overwritten"],
                "clinical_rubric_axes": clinical_axes,
                "fatal_failures": review.get("fatal_failures", []),
                "safety_unknown": rubric is None or bool(rubric["fatal_conditions"]) and review.get("fatal_review_complete") is not True,
                "review_type": review.get("reviewer_type"), "task_input_sha256": row.get("task_input_sha256"),
                "comparison_cohort": row.get("comparison_cohort"),
                "penalty_zero": normalized is not None and (status in FAILED or truncated is True and normalized["truncated_outcome"] == "zero"),
                "source_observed_metrics": _performance(row), "metrics_scope": row.get("performance_scope", "source_observed_row_only; phase scopes unknown"),
                "tokens_scope": row.get("tokens_scope", "unknown"), "identity_status": row.get("identity_status", "unknown"),
                "model_execution_eligible": row.get("model_execution_eligible"), "original_unknowns": row.get("unknown", []),
                "original_helper_receipt_status": row.get("original_helper_receipt_status"),
                "original_claim_eligible": row.get("claim_eligible"), "original_domain_eligible": row.get("domain_eligible")}
        cell["draft_stage_value"] = _draft_stage_value(cell, review, rubric, normalized) if review else None
        cells.append(cell)
        group_key = (item["model_id"], item.get("model_revision"), item["backend_id"], item["arm_id"], cell["analysis_condition_sha256"])
        if "planned_analysis_condition" in item:
            group_key += (canonical_digest(item["planned_analysis_condition"]),)
        groups[group_key].append(cell)
    group_reports = []
    scorecard_groups = []
    for key, values in groups.items():
        eligible = normalized is not None and not missing_rubrics
        primary = _aggregate(values, normalized) if eligible else None
        scorecard_group = build_domain_expert_scorecard_group(
            values,
            model_id=key[0],
            model_revision=key[1],
            backend_id=key[2],
            arm_id=key[3],
            policy=normalized if eligible else None,
            primary_aggregate=primary,
            scoring_basis="model_scoring_policy_matrix",
        )
        scorecard_groups.append(scorecard_group)
        group_reports.append({"model_id": key[0], "model_revision": key[1], "backend_id": key[2], "arm_id": key[3],
                              "analysis_condition": values[0]["analysis_condition"], "analysis_condition_sha256": key[4],
                              "planned_analysis_condition": values[0]["planned_analysis_condition"],
                              "unknown_condition_fields": values[0]["unknown_condition_fields"],
                              "planned": len(values), "observed": sum(v["status"] != "missing" for v in values),
                              "failed": sum(v["status"] in FAILED for v in values), "missing": sum(v["status"] == "missing" for v in values),
                              "completed": sum(v["status"] == "completed" for v in values), "truncated": sum(v["truncated"] is True for v in values), "termination_unknown": sum(v["termination_status"] == "unknown" for v in values), "termination_not_applicable": sum(v["termination_status"] == "not_applicable" for v in values),
                              "fatal_failures_n": sum(len(v["fatal_failures"]) for v in values), "safety_unknown_n": sum(v["safety_unknown"] for v in values),
                              "primary": primary, "sensitivity": [{"profile_id": p["profile_id"], **_aggregate(values, {**normalized, **p})}
                                                                      for p in normalized["sensitivity_profiles"]] if eligible else [],
                              "domain_expert_scorecard": scorecard_group})
    domain_expert_scorecard = {
        "schema_version": SCORECARD_SCHEMA,
        "authority_boundary": (
            "Descriptive 6-axis scorecard separating model-prose autonomy, origin-pure model expertise, "
            "end-to-end grower utility, truncation hygiene, and binary safety blockers. "
            "Reviewer types and unknown denominators remain explicit; never human expert certification or promotion authority."
        ),
        "groups": scorecard_groups,
    }
    pairs = []
    for (left_key, left), (right_key, right) in itertools.combinations(groups.items(), 2):
        lookup = {(v["suite_id"], v["case_id"], v["trial_id"]): v for v in right}
        left_keys = {(v["suite_id"], v["case_id"], v["trial_id"]) for v in left}
        deltas = []; incompatible = unmatched = unscored = identity_incomplete = source_mismatch = 0
        for a in left:
            b = lookup.get((a["suite_id"], a["case_id"], a["trial_id"]))
            if b is None:
                unmatched += 1; continue
            dims = list(normalized["dimension_weights"]) if normalized else list(OUTCOME_DIMENSIONS)
            complete_identity = not a["unknown_condition_fields"] and not b["unknown_condition_fields"]
            source_compatible = a["analysis_condition"]["source_sha256"] == b["analysis_condition"]["source_sha256"]
            if not complete_identity:
                identity_incomplete += 1
            elif not source_compatible:
                source_mismatch += 1
            same = (complete_identity and source_compatible and (frozen is None or binding_status == "prospective_canonical_inputs_bound")
                    and a["comparison_cohort"] is not None and a["comparison_cohort"] == b["comparison_cohort"]
                    and a["task_input_sha256"] is not None and a["task_input_sha256"] == b["task_input_sha256"]
                    and all(a["criterion_mask"][dim] == b["criterion_mask"][dim] for dim in dims))
            if not same:
                incompatible += 1; continue
            if normalized:
                av, bv = _cell_value(a, normalized), _cell_value(b, normalized)
                if av is not None and bv is not None:
                    deltas.append((canonical_digest([a["domain_id"], a["cluster_id"]]), bv - av))
                else:
                    unscored += 1
            else:
                unscored += 1
        pairs.append({"left": list(left_key), "right": list(right_key), "paired_scored_n": len(deltas),
                      "left_analysis_condition": left[0]["analysis_condition"], "right_analysis_condition": right[0]["analysis_condition"],
                      "condition_differences": [key for key in CONDITION_FIELDS if left[0]["analysis_condition"][key] != right[0]["analysis_condition"][key]],
                      "identity_incomplete_n": identity_incomplete, "source_mismatch_n": source_mismatch,
                      "incomparable_n": incompatible, "unmatched_left_n": unmatched,
                      "unmatched_right_n": len(set(lookup) - left_keys), "unscored_compatible_n": unscored,
                      "interval": _interval(deltas),
                      "ranking_authorized": False})
    return {"schema_version": SCHEMA, "status": "blocked_missing_policy" if normalized is None else "partial_unknown" if missing_rubrics or any(g["primary"]["score"] is None for g in group_reports) or frozen is not None and binding_status != "prospective_canonical_inputs_bound" else "descriptive_complete",
            "policy_sha256": canonical_digest(policy) if policy else None, "policy_bound_to_plan": policy_bound,
            "policy_preregistration_verified": False,
            "controller_binding_status": binding_status,
            "weight_authority": "project_choice" if policy else None, "missing_rubric_case_ids": sorted(missing_rubrics),
            "planned_n": len(matrix), "observed_n": len(observed), "reviewed_n": len(review_map),
            "domain_expert_scorecard": domain_expert_scorecard,
            "groups": group_reports, "cells": cells, "contrasts": pairs, "promotion_allowed": False,
            "limitations": ["Exposed descriptive development data; no independent competence or release claim.",
                            "Unknown labels retain fixed denominators; tool correctness is separate from outcome composites.",
                            "Weights are supplied project choices; synthetic/triage/oracle records are not expert certification.",
                            "Timing scopes, precision, service identity and output lengths require separate comparability checks."]}
