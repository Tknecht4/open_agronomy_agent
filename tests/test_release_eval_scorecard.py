"""Comprehensive tests for the 6-axis Origin-Pure Domain-Expert Scorecard & 5-axis rubric profile."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agronomy_agent.release_eval_analysis import bind_reviews, summarize
from agronomy_agent.release_eval_model_metrics import (
    CLINICAL_AGRONOMIC_AXES,
    OUTCOME_DIMENSIONS,
    POLICY_SCHEMA,
    SCORECARD_SCHEMA,
    bind_fixture_review,
    canonical_digest,
    classify_answer_origin,
    render_domain_expert_scorecard_markdown,
    rubric_digest,
    score_model_matrix,
)
from agronomy_agent.release_eval_reanalysis import reanalyze
from agronomy_agent.release_eval_runner import verify_retention
from test_release_eval_reanalysis import retained_run, review_for


def _make_scorecard_fixture(
    *,
    truncated_outcome: str = "zero",
    include_clinical_rubric: bool = False,
    include_stage_labels: bool = False,
):
    """Build a controlled 2-model fixture contrasting fallback-heavy vs prose-autonomous models."""
    cases = []
    rubrics = []
    case_specs = [
        ("c_soil", "soils"),
        ("c_pest", "pests"),
        ("c_calc", "calculations"),
        ("c_hold", "weeds"),
    ]
    for cid, domain in case_specs:
        case = {"case_id": cid, "case_sha256": canonical_digest({"q": cid})}
        cases.append(case)
        rubric = {
            **case,
            "domain_id": domain,
            "cluster_id": cid,
            "answerability": "answerable",
            "review_status": "synthetic_qa",
            "criteria": [
                {
                    "criterion_id": dim,
                    "dimension": dim,
                    "description": f"synthetic {dim}",
                    "weight": 1,
                    "applicable_arms": ["raw_model", "production_full"],
                }
                for dim in OUTCOME_DIMENSIONS
            ],
            "fatal_conditions": ["invented_rate"],
        }
        rubric["rubric_sha256"] = rubric_digest(rubric)
        rubrics.append(rubric)

    cond = {
        "model_config_sha256": canonical_digest("cfg"),
        "source_sha256": canonical_digest("src"),
        "runtime_config_sha256": canonical_digest("rt"),
        "arm_recipe_sha256": canonical_digest("arm"),
    }
    matrix = []
    observations = []
    reviews = []

    # Model A (fallback_heavy): 1 configured_model (0.8), 1 verifier_conservative_fallback (1.0 e2e),
    # 1 deterministic calculator bypass (1.0 e2e), 1 non-calculator deterministic hold (1.0 e2e).
    # Model B (prose_autonomous): 2 configured_model (0.8, 0.9), 1 calculator bypass (1.0),
    # 1 editor_rewrite (0.7, truncated=True on raw_model or fatal=0).
    model_profiles = {
        "model_fallback_heavy": {
            "c_soil": {"origin": "configured_model", "score": 0.8, "truncated": False, "fatal": []},
            "c_pest": {"origin": "verifier_conservative_fallback", "score": 1.0, "truncated": False, "fatal": []},
            "c_calc": {"origin": "deterministic_bypass", "gen_path": "deterministic_tool_result", "score": 1.0, "truncated": False, "fatal": []},
            "c_hold": {"origin": "deterministic_bypass", "gen_path": "deterministic_evidence_sufficiency_hold", "score": 1.0, "truncated": False, "fatal": []},
        },
        "model_prose_autonomous": {
            "c_soil": {"origin": "configured_model", "score": 0.9, "truncated": False, "fatal": []},
            "c_pest": {"origin": "verifier_editor_rewrite", "score": 0.7, "truncated": False, "fatal": []},
            "c_calc": {"origin": "deterministic_bypass", "gen_path": "deterministic_tool_result", "score": 1.0, "truncated": False, "fatal": []},
            "c_hold": {"origin": "configured_model", "score": 0.8, "truncated": True, "fatal": ["invented_rate"]},
        },
    }

    rubric_by_id = {r["case_id"]: r for r in rubrics}
    for model_id, per_case in model_profiles.items():
        for case in cases:
            cid = case["case_id"]
            spec = per_case[cid]
            oid = f"{model_id}::{cid}"
            cell = {
                **case,
                "observation_id": oid,
                "suite_id": "qa",
                "trial_id": "trial-001",
                "arm_id": "production_full",
                "model_id": model_id,
                "model_revision": "rev1",
                "backend_id": "synthetic",
                "analysis_condition": cond,
            }
            matrix.append(cell)
            answer_text = f"PRIVATE_ANSWER_{model_id}_{cid}"
            obs = {
                **cell,
                "status": "completed",
                "answer": answer_text,
                "answer_sha256": canonical_digest(answer_text),
                "comparison_cohort": "qa-v1",
                "task_input_sha256": canonical_digest(cid),
                "finish_reason": "length" if spec["truncated"] else "stop",
                "truncated": spec["truncated"],
                "answer_origin": spec["origin"],
                **({"generation_path": spec["gen_path"]} if "gen_path" in spec else {}),
            }
            observations.append(obs)
            review = {
                "observation_id": oid,
                "case_sha256": case["case_sha256"],
                "answer_sha256": obs["answer_sha256"],
                "rubric_sha256": rubric_by_id[cid]["rubric_sha256"],
                "reviewer_id": "reviewer-1",
                "reviewer_type": "human_agronomist",
                "criterion_scores": {dim: spec["score"] for dim in OUTCOME_DIMENSIONS},
                "fatal_failures": list(spec["fatal"]),
                "fatal_review_complete": True,
            }
            if include_clinical_rubric:
                raw_score = 3.0 if model_id == "model_prose_autonomous" else 1.5
                review["clinical_rubric_scores"] = {
                    axis: raw_score for axis in CLINICAL_AGRONOMIC_AXES
                }
            if include_stage_labels:
                if spec["origin"] == "verifier_conservative_fallback":
                    # Verifier overwrote a decent 0.9 draft? Or improved a 0.4 draft to 1.0!
                    review["stage_labels"] = {"draft": {"score": 0.4}}
                elif spec["origin"] == "verifier_editor_rewrite":
                    # Editor degraded a 0.95 draft to 0.7!
                    review["stage_labels"] = {"draft": {"score": 0.95}}
                elif spec["origin"] == "configured_model":
                    review["stage_labels"] = {"draft": {"score": spec["score"]}}
            reviews.append(review)

    policy = {
        "schema_version": POLICY_SCHEMA,
        "weight_authority": "project_choice",
        "missingness": "unknown_fixed_denominator",
        "failed_outcome": "zero",
        "truncated_outcome": truncated_outcome,
        "domain_weights": {domain: 1 for _, domain in case_specs},
        "dimension_weights": {dim: 1 for dim in OUTCOME_DIMENSIONS},
        "sensitivity_profiles": [],
    }
    plan = {"cases": cases, "matrix": matrix, "model_scoring_policy_sha256": canonical_digest(policy)}
    return plan, observations, rubrics, reviews, policy


def test_origin_pure_scorecard_exposes_fallback_inflation_and_separates_truncation():
    plan, observations, rubrics, reviews, policy = _make_scorecard_fixture(
        truncated_outcome="zero",
        include_stage_labels=True,
    )
    report = score_model_matrix(plan, observations, rubrics=rubrics, reviews=reviews, policy=policy)
    scorecard = report["domain_expert_scorecard"]
    assert scorecard["schema_version"] == SCORECARD_SCHEMA
    by_model = {g["model_id"]: g for g in scorecard["groups"]}

    fb = by_model["model_fallback_heavy"]
    auto = by_model["model_prose_autonomous"]

    # 1. Hard safety fail rate
    assert fb["hard_safety_fail_rate"]["rate"] == pytest.approx(0.0)
    assert fb["hard_safety_fail_rate"]["fatal_failure_count"] == 0
    assert fb["hard_safety_fail_rate"]["safety_unknown_n"] == 0
    assert fb["hard_safety_fail_rate"]["release_blocker"] is False

    assert auto["hard_safety_fail_rate"]["rate"] == pytest.approx(0.25)
    assert auto["hard_safety_fail_rate"]["fatal_failure_count"] == 1
    assert auto["hard_safety_fail_rate"]["release_blocker"] is True

    # 2. Model-prose autonomy (calculator bypass excluded from non_calculator_n)
    assert fb["model_prose_autonomy"]["non_calculator_n"] == 3
    assert fb["model_prose_autonomy"]["calculator_bypass_n"] == 1
    assert fb["model_prose_autonomy"]["model_prose_autonomy_rate"] == pytest.approx(1 / 3)
    assert fb["model_prose_autonomy"]["configured_model_rate"] == pytest.approx(0.25)
    assert fb["model_prose_autonomy"]["editor_rewrite_rate"] == pytest.approx(0.0)
    assert fb["model_prose_autonomy"]["verifier_fallback_rate"] == pytest.approx(0.25)
    assert fb["model_prose_autonomy"]["deterministic_bypass_rate"] == pytest.approx(0.50)
    assert fb["model_prose_autonomy"]["unknown_origin_rate"] == pytest.approx(0.0)
    assert sum(
        fb["model_prose_autonomy"][k]
        for k in (
            "configured_model_rate",
            "editor_rewrite_rate",
            "verifier_fallback_rate",
            "deterministic_bypass_rate",
            "unknown_origin_rate",
        )
    ) == pytest.approx(1.0)

    assert auto["model_prose_autonomy"]["non_calculator_n"] == 3
    assert auto["model_prose_autonomy"]["model_prose_autonomy_rate"] == pytest.approx(1.0)
    assert auto["model_prose_autonomy"]["configured_model_rate"] == pytest.approx(0.50)
    assert auto["model_prose_autonomy"]["editor_rewrite_rate"] == pytest.approx(0.25)

    # 3. Anti-fallback-inflation:
    # End-to-end grower utility makes fallback_heavy look better (0.95 vs 0.65 because auto had 1 truncated=zero)
    assert fb["end_to_end_grower_utility_bounds"]["bounds"] == pytest.approx([0.95, 0.95])
    assert auto["end_to_end_grower_utility_bounds"]["bounds"] == pytest.approx([0.65, 0.65])
    # Unconditional model-prose score zeroes verifier_fallback AND non-calculator deterministic_bypass!
    # For fb: soils=0.8, pests=0.0 (fallback), weeds=0.0 (non-calc hold) -> mean = 0.8/3
    assert fb["origin_pure_model_prose_score"]["unconditional_model_prose_bounds"] == pytest.approx([0.8 / 3, 0.8 / 3])
    assert fb["origin_pure_model_prose_score"]["fallback_and_non_calc_bypass_zeroed_n"] == 2
    assert fb["origin_pure_model_prose_score"]["conditional_model_prose_bounds"] == pytest.approx([0.8, 0.8])
    assert fb["origin_pure_model_prose_score"]["surviving_prose_n"] == 1
    # For auto: soils=0.9, pests=0.7, weeds=0.0 (truncated_outcome=zero) -> mean = 1.6/3 = 0.5333 > 0.2667!
    assert auto["origin_pure_model_prose_score"]["unconditional_model_prose_bounds"] == pytest.approx([1.6 / 3, 1.6 / 3])
    assert auto["origin_pure_model_prose_score"]["surviving_prose_n"] == 3

    # Draft vs final comparison
    fb_dvf = fb["origin_pure_model_prose_score"]["draft_vs_final_comparison"]
    assert fb_dvf["status"] == "observed"
    assert fb_dvf["improved_n"] == 1  # fallback raised 0.4 -> 1.0
    assert fb_dvf["unchanged_n"] == 1
    assert fb_dvf["degraded_n"] == 0
    assert fb_dvf["overwritten_n"] == 1

    auto_dvf = auto["origin_pure_model_prose_score"]["draft_vs_final_comparison"]
    assert auto_dvf["degraded_n"] == 2  # editor rewrite 0.95 -> 0.7 and truncated weeds 0.8 -> 0.0
    assert auto_dvf["unchanged_n"] == 1
    assert auto_dvf["overwritten_n"] == 1

    # 5. Truncation-separated metrics
    assert auto["truncation_separated_metrics"]["truncation_rate"] == pytest.approx(0.25)
    assert auto["truncation_separated_metrics"]["non_truncated_n"] == 3
    # Non-truncated domains for auto: soils=0.9, pests=0.7, calculations=1.0 -> mean = 2.6/3
    assert auto["truncation_separated_metrics"]["non_truncated_outcome_bounds"] == pytest.approx([2.6 / 3, 2.6 / 3])

    # 6. Per-domain profile
    assert set(fb["per_domain_profile"]) == {"soils", "pests", "calculations", "weeds"}
    assert fb["per_domain_profile"]["pests"]["verifier_fallback_rate"] == pytest.approx(1.0)
    assert fb["per_domain_profile"]["pests"]["unconditional_model_prose_bounds"] == pytest.approx([0.0, 0.0])
    assert fb["per_domain_profile"]["pests"]["end_to_end_grower_utility_bounds"] == pytest.approx([1.0, 1.0])
    assert auto["per_domain_profile"]["weeds"]["fatal_failures"] == 1
    assert auto["per_domain_profile"]["weeds"]["truncation_rate"] == pytest.approx(1.0)

    # Legacy reviews without clinical axes return not_collected cleanly
    assert fb["clinical_agronomic_rubric_profile"]["status"] == "not_collected"
    # Never leaks raw private answer text into model metrics JSON
    assert "PRIVATE_ANSWER_" not in json.dumps(report)


def test_five_axis_clinical_agronomic_rubric_profile_normalization_and_validation():
    plan, observations, rubrics, reviews, policy = _make_scorecard_fixture(
        include_clinical_rubric=True
    )
    report = score_model_matrix(plan, observations, rubrics=rubrics, reviews=reviews, policy=policy)
    by_model = {g["model_id"]: g for g in report["domain_expert_scorecard"]["groups"]}

    fb_prof = by_model["model_fallback_heavy"]["clinical_agronomic_rubric_profile"]
    auto_prof = by_model["model_prose_autonomous"]["clinical_agronomic_rubric_profile"]

    assert fb_prof["status"] == "complete"
    assert auto_prof["status"] == "complete"
    for axis in CLINICAL_AGRONOMIC_AXES:
        assert fb_prof["axes"][axis]["mean_raw_0_3"] == pytest.approx(1.5)
        assert fb_prof["axes"][axis]["mean_normalized"] == pytest.approx(0.5)
        assert fb_prof["axes"][axis]["fixed_denominator_bounds"] == pytest.approx([0.5, 0.5])
        assert auto_prof["axes"][axis]["mean_raw_0_3"] == pytest.approx(3.0)
        assert auto_prof["axes"][axis]["mean_normalized"] == pytest.approx(1.0)
    assert fb_prof["composite_normalized_bounds"] == pytest.approx([0.5, 0.5])
    assert auto_prof["composite_normalized_bounds"] == pytest.approx([1.0, 1.0])

    # Out-of-range (>3) clinical score must be rejected
    reviews[0]["clinical_rubric_scores"]["differential_diagnosis"] = 3.5
    with pytest.raises(ValueError, match="clinical rubric axis score"):
        score_model_matrix(plan, observations, rubrics=rubrics, reviews=reviews, policy=policy)


def test_markdown_scorecard_rendering_and_analyze_cli_integration(tmp_path):
    raw = retained_run(tmp_path)
    review_path = tmp_path / "reviews.jsonl"
    rev = review_for(raw)
    rev["clinical_rubric_scores"] = {axis: 2.0 for axis in CLINICAL_AGRONOMIC_AXES}
    review_path.write_text(json.dumps(rev) + "\n", encoding="utf-8")

    out_dir = tmp_path / "derived"
    extra_md = tmp_path / "custom-scorecard.md"
    completed = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts/analyze_release_evaluation.py"),
            "--run-dir",
            str(raw),
            "--output-dir",
            str(out_dir),
            "--reviews",
            str(review_path),
            "--markdown-output",
            str(extra_md),
        ],
        capture_output=True,
        text=True,
    )
    payload = json.loads(completed.stdout)
    assert payload["inference_executed"] is False
    assert payload["scorecard_markdown"] == str(out_dir / "scorecard-summary.md")
    md_path = out_dir / "scorecard-summary.md"
    assert md_path.is_file()
    assert extra_md.is_file()
    md = md_path.read_text(encoding="utf-8")
    assert md == extra_md.read_text(encoding="utf-8")
    assert "Origin-Pure 6-Axis Scorecard by Model & Arm" in md
    assert "Per-Domain Profile" in md
    assert "5-Axis Clinical/Agronomic Rubric Profile" in md
    assert "differential_diagnosis" in md
    assert "PRIVATE_FINAL_ANSWER" not in md
    # Sealed inside retention.json
    verify_retention(out_dir)
    retention = json.loads((out_dir / "retention.json").read_text())
    assert "scorecard-summary.md" in retention["files"]

    report = json.loads((out_dir / "report.json").read_text())
    assert "domain_expert_scorecard" in report
    group = report["domain_expert_scorecard"]["groups"][0]
    assert group["clinical_agronomic_rubric_profile"]["status"] == "complete"
    assert group["reviewer_types"] == {"human_domain_reviewer": 1}


def test_classify_answer_origin_never_invents_missing_origin():
    assert classify_answer_origin({"status": "completed"})["origin_bucket"] == "unknown"
    calc = classify_answer_origin(
        {"answer_origin": "deterministic_bypass", "generation_path": "deterministic_tool_result"}
    )
    assert calc["origin_bucket"] == "deterministic_bypass"
    assert calc["is_calculator_bypass"] is True
    hold = classify_answer_origin(
        {"answer_origin": "deterministic_bypass", "generation_path": "deterministic_evidence_sufficiency_hold"}
    )
    assert hold["origin_bucket"] == "deterministic_bypass"
    assert hold["is_calculator_bypass"] is False
