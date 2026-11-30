"""Tests for --final-suite execution deduplication, --raw-max-tokens, and --model-config E4B."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agronomy_agent.final_evaluation import (
    FINAL_SUITE_ID,
    build_execution_deduplication_plan,
    canonical_execution_key,
    normalized_worker_case_hash,
)
from agronomy_agent.release_eval_reanalysis import read_completed_run, reanalyze
from agronomy_agent.release_eval_runner import (
    apply_execution_overrides,
    load_effective_registry,
    run_suite,
    verify_retention,
)
from agronomy_agent.release_evaluation import (
    DEFAULT_REGISTRY,
    ROOT,
    build_plan,
    load_registry,
)


def _write_synthetic_overlapping_registry(tmp_path: Path) -> Path:
    base = json.loads(DEFAULT_REGISTRY.read_text(encoding="utf-8"))
    # Two suites sharing 2 identical questions + 1 distinct question (different field_context)
    suite_a_path = tmp_path / "suite_a.jsonl"
    suite_b_path = tmp_path / "suite_b.jsonl"
    suite_a_rows = [
        {
            "case_id": "a_calc",
            "scenario_family": "seed_rate",
            "lane": "harness",
            "question": "Convert 100 lb/ac to kg/ha.",
            "field_context": {},
            "assertions": {"tool_status": "ready"},
            "scoring_method": "numeric_tolerance",
            "reference_numeric": 112.085,
            "reference_unit": "kg/ha",
            "absolute_tolerance": 0.5,
            "review_required": False,
        },
        {
            "case_id": "a_concept",
            "scenario_family": "crop_rotation",
            "lane": "agronomy",
            "question": "Explain why crop rotation helps break disease cycles.",
            "field_context": {"crop": "canola"},
            "assertions": {},
            "review_required": True,
        },
        {
            "case_id": "a_ctx_variant",
            "scenario_family": "regional",
            "lane": "agronomy",
            "question": "What should I scout first in spring wheat?",
            "field_context": {},
            "assertions": {},
            "review_required": True,
        },
    ]
    suite_b_rows = [
        # Byte-identical worker_case input to a_calc (different case_id/suite/family)
        {
            "case_id": "b_calc_dup",
            "scenario_family": "composite_wrapper",
            "lane": "harness",
            "question": "Convert 100 lb/ac to kg/ha.",
            "field_context": {},
            "assertions": {},
            "scoring_method": "numeric_tolerance",
            "reference_numeric": 112.085,
            "reference_unit": "kg/ha",
            "absolute_tolerance": 0.5,
            "review_required": False,
        },
        # Byte-identical worker_case input to a_concept
        {
            "case_id": "b_concept_dup",
            "scenario_family": "composite_wrapper",
            "lane": "agronomy",
            "question": "Explain why crop rotation helps break disease cycles.",
            "field_context": {"crop": "canola"},
            "assertions": {},
            "review_required": True,
        },
        # SAME question as a_ctx_variant, DIFFERENT field_context -> MUST NOT be deduplicated!
        {
            "case_id": "b_ctx_different",
            "scenario_family": "regional",
            "lane": "agronomy",
            "question": "What should I scout first in spring wheat?",
            "field_context": {"province_state": "Saskatchewan"},
            "assertions": {},
            "review_required": True,
        },
    ]
    suite_a_path.write_text("".join(json.dumps(r) + "\n" for r in suite_a_rows), encoding="utf-8")
    suite_b_path.write_text("".join(json.dumps(r) + "\n" for r in suite_b_rows), encoding="utf-8")
    return suite_a_path, suite_b_path, base


def test_canonical_execution_key_strictly_matches_exact_worker_inputs():
    base_case = {
        "case_id": "c1",
        "scenario_family": "fam1",
        "lane": "agronomy",
        "question": "How does soil compaction affect root growth?",
        "field_context": {"crop": "wheat"},
        "assertions": {},
        "review_required": True,
    }
    identical_alias = {
        **base_case,
        "case_id": "wrapper::c1",
        "scenario_family": "wrapper_fam",
        "assertions": {"tool_status": "ready"},
        "reference_answer": "Controller-only gold never enters worker_case hash",
    }
    diff_context = {**base_case, "field_context": {"crop": "canola"}}
    diff_question = {**base_case, "question": "How does soil compaction affect root growth? "}
    diff_fault = {**base_case, "synthetic_fault": {"kind": "backend_unavailable", "fail_calls": 1}}

    assert normalized_worker_case_hash(base_case) == normalized_worker_case_hash(identical_alias)
    assert normalized_worker_case_hash(base_case) != normalized_worker_case_hash(diff_context)
    assert normalized_worker_case_hash(base_case) != normalized_worker_case_hash(diff_question)
    assert normalized_worker_case_hash(base_case) != normalized_worker_case_hash(diff_fault)

    cell = {"arm_id": "production_full", "trial_id": "trial-001", "backend": "mlx"}
    assert canonical_execution_key(cell, base_case, max_tokens=640) == canonical_execution_key(
        cell, identical_alias, max_tokens=640
    )
    assert canonical_execution_key(cell, base_case, max_tokens=640) != canonical_execution_key(
        {**cell, "arm_id": "raw_model"}, base_case, max_tokens=640
    )
    assert canonical_execution_key(cell, base_case, max_tokens=640) != canonical_execution_key(
        {**cell, "trial_id": "trial-002"}, base_case, max_tokens=640
    )
    assert canonical_execution_key(cell, base_case, max_tokens=640) != canonical_execution_key(
        cell, base_case, max_tokens=1280
    )


def test_deduplicated_execution_runs_unique_cells_once_and_projects_immutable_aliases(tmp_path, monkeypatch):
    import agronomy_agent.release_eval_runner as runner

    suite_a_path, suite_b_path, base = _write_synthetic_overlapping_registry(tmp_path)
    # Build a synthetic registry inside ROOT-compatible layout via monkeypatching checked_path
    registry = {
        **base,
        "arms": ["raw_model", "production_full"],
        "profiles": {
            **base["profiles"],
            "ci": {"backend": "mock", "trials": 1, "performance_repeats": 1},
        },
        "suites": [
            {
                "id": "suite_a",
                "path": str(suite_a_path),
                "format": "scenario",
                "profiles": ["ci"],
                "exposure": "exposed_development",
                "required": True,
            },
            {
                "id": "suite_b",
                "path": str(suite_b_path),
                "format": "scenario",
                "profiles": ["ci"],
                "exposure": "exposed_development",
                "required": True,
            },
        ],
    }

    orig_checked_path = runner.checked_path
    import agronomy_agent.release_evaluation as evaluation

    def _checked(root, value):
        p = Path(value)
        if p.is_absolute() and p.is_relative_to(tmp_path):
            return p
        return orig_checked_path(root, value)

    monkeypatch.setattr(evaluation, "checked_path", _checked)
    monkeypatch.setattr(runner, "checked_path", _checked)
    monkeypatch.setattr(runner, "load_registry", lambda path, root=ROOT: dict(registry))

    dispatched_specs = []

    def _fake_subprocess(spec, *, timeout):
        if spec["kind"] != "product":
            return {"component": spec["kind"], "status": "pass", "checks": [], "metrics": {}}
        dispatched_specs.append(spec)
        return runner.execute_worker(spec)

    monkeypatch.setattr(runner, "_subprocess_cell", _fake_subprocess)

    # 1. Deduplicated execution + --raw-max-tokens 1280
    out_dedup = tmp_path / "run-dedup"
    report = run_suite(
        registry_path=DEFAULT_REGISTRY,
        profile="ci",
        output_dir=out_dedup,
        run_id="dedup-test",
        raw_max_tokens=1280,
        deduplicate_questions=True,
    )

    # 6 gross case rows * 2 arms * 1 trial = 12 gross model rows.
    # 2 duplicate cases * 2 arms = 4 deduplicated aliases -> ONLY 8 unique worker executions!
    assert report["execution_deduplication"]["enabled"] is True
    assert report["execution_deduplication"]["gross_model_rows"] == 12
    assert report["execution_deduplication"]["unique_model_executions"] == 8
    assert report["execution_deduplication"]["deduplicated_alias_rows"] == 4
    assert report["execution_deduplication"]["estimated_gpu_savings_pct"] == pytest.approx(33.33)
    assert len(dispatched_specs) == 8

    # Verify --raw-max-tokens 1280 flowed to raw_model specs while production_full stayed 640
    raw_specs = [s for s in dispatched_specs if s["cell"]["arm_id"] == "raw_model"]
    prod_specs = [s for s in dispatched_specs if s["cell"]["arm_id"] == "production_full"]
    assert raw_specs and all(s["max_tokens"] == 1280 for s in raw_specs)
    assert prod_specs and all(s["max_tokens"] == 640 for s in prod_specs)
    assert report["sampling"]["raw_model_max_tokens"] == 1280

    # Verify all 12 logical observations exist in ledger and pass full immutable retention + reanalysis!
    completed_run = read_completed_run(out_dedup)
    verify_retention(out_dedup)
    assert len(completed_run["observations"]) == 12
    by_case_arm = {
        (row["suite_id"], row["case_id"], row["arm_id"]): row
        for row in completed_run["observations"]
    }
    # Check projected alias provenance tags
    alias_row = by_case_arm[("suite_b", "b_calc_dup", "production_full")]
    primary_row = by_case_arm[("suite_a", "a_calc", "production_full")]
    assert alias_row["deduplication_role"] == "projected_alias"
    assert alias_row["deduplicated_from_case_id"] == "a_calc"
    assert alias_row["deduplicated_from_suite_id"] == "suite_a"
    assert alias_row["deduplicated_from_observation_id"] == primary_row["observation_id"]
    assert alias_row["canonical_execution_key"] == primary_row["canonical_execution_key"]
    assert alias_row["answer_sha256"] == primary_row["answer_sha256"]
    assert alias_row["independent_score"]["score"] == 100.0

    # Check raw_model recorded requested_max_tokens=1280 in execution_metadata & reference_receipt
    raw_row = by_case_arm[("suite_a", "a_concept", "raw_model")]
    assert raw_row["execution_metadata"]["requested_max_tokens"] == 1280
    assert raw_row["turns"][0]["reference_receipt"]["requested_max_tokens"] == 1280

    # Different field_context case was NOT deduplicated!
    diff_ctx_row = by_case_arm[("suite_b", "b_ctx_different", "production_full")]
    assert diff_ctx_row["deduplication_role"] == "primary"
    assert "deduplicated_from_case_id" not in diff_ctx_row

    # Offline reanalysis succeeds on deduplicated run!
    derived = tmp_path / "derived-dedup"
    reanalyzed = reanalyze(run_dir=out_dedup, output_dir=derived)
    assert reanalyzed["counts"]["observed"] == 12
    verify_retention(derived)

    # 2. --no-deduplicate-questions opt-out executes all 12 gross rows
    dispatched_specs.clear()
    out_legacy = tmp_path / "run-no-dedup"
    report_legacy = run_suite(
        registry_path=DEFAULT_REGISTRY,
        profile="ci",
        output_dir=out_legacy,
        run_id="no-dedup-test",
        deduplicate_questions=False,
    )
    assert len(dispatched_specs) == 12
    assert "execution_deduplication" not in report_legacy


def test_e4b_model_config_mirrors_model_yaml_and_dry_run_resolves_e4b(tmp_path):
    e2b_cfg = yaml.safe_load((ROOT / "configs/model.yaml").read_text(encoding="utf-8"))
    e4b_path = ROOT / "configs/model_gemma4_e4b.yaml"
    assert e4b_path.is_file()
    e4b_cfg = yaml.safe_load(e4b_path.read_text(encoding="utf-8"))

    expected_model = "mlx-community/gemma-4-e4b-it-4bit"
    expected_rev = "475b9088d29754a3379866cf5aeb6b41acd313c2"
    assert e4b_cfg["model_id"] == expected_model
    assert e4b_cfg["serving_model_id"] == expected_model
    assert e4b_cfg["assistant_model_id"] == expected_model
    assert e4b_cfg["assistant_model_revision"] == expected_rev
    assert e4b_cfg["assistant_verifier_model_id"] == expected_model
    assert e4b_cfg["model_revision"] == expected_rev
    assert e4b_cfg["prompt_cache_enabled"] is False
    assert e4b_cfg["answer_verification"]["model_id"] == expected_model
    assert e4b_cfg["answer_verification"]["model_revision"] == expected_rev
    assert e4b_cfg["answer_verification"]["max_tokens"] == 512
    assert e4b_cfg["max_tokens"] == e2b_cfg["max_tokens"] == 640

    # CLI --dry-run with --model-config configs/model_gemma4_e4b.yaml --raw-max-tokens 1280
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/run_release_evaluation.py"),
            "--profile",
            "baseline",
            "--model-config",
            "configs/model_gemma4_e4b.yaml",
            "--raw-max-tokens",
            "1280",
            "--deduplicate-questions",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    dry = json.loads(completed.stdout)
    assert dry["model"]["id"] == expected_model
    assert dry["model"]["revision"] == expected_rev
    assert dry["model"]["config_sha256"] == hashlib.sha256(e4b_path.read_bytes()).hexdigest()
    assert dry["sampling"]["max_tokens"] == 640
    assert dry["sampling"]["raw_model_max_tokens"] == 1280
    assert "execution_deduplication" in dry
    for key in ("gross_model_rows", "unique_model_executions", "deduplicated_alias_rows", "estimated_gpu_savings_pct"):
        assert key in dry["execution_deduplication"]


def test_final_suite_dry_run_with_e4b_model_config_and_deduplication(tmp_path):
    """Exercise the exact --final-suite --model-config configs/model_gemma4_e4b.yaml --dry-run contract."""
    from agronomy_agent.final_evaluation import CATALOG_PATH, CATALOG_SCHEMA, final_registry

    # Construct a self-contained root with overlapping final-suite entries + E4B config
    (tmp_path / "configs").mkdir(parents=True)
    (tmp_path / "data/eval").mkdir(parents=True)
    (tmp_path / "configs/release_evaluation_v1.json").write_bytes(DEFAULT_REGISTRY.read_bytes())
    (tmp_path / "configs/model_gemma4_e4b.yaml").write_bytes(
        (ROOT / "configs/model_gemma4_e4b.yaml").read_bytes()
    )
    (tmp_path / "configs/rag.yaml").write_bytes((ROOT / "configs/rag.yaml").read_bytes())

    q_row = {"eval_id": "q1", "question": "What is target canola plant stand?", "reference_answer": "5-8 plants/ft2."}
    q_dup = {"eval_id": "wrap::q1", "question": "What is target canola plant stand?", "reference_answer": "5-8 plants/ft2."}
    (tmp_path / "data/eval/base_suite.jsonl").write_text(json.dumps(q_row) + "\n", encoding="utf-8")
    (tmp_path / "data/eval/wrapper_suite.jsonl").write_text(json.dumps(q_dup) + "\n", encoding="utf-8")

    catalog = {
        "schema_version": CATALOG_SCHEMA,
        "suite_id": FINAL_SUITE_ID,
        "whole_run_timeout_seconds": 3600,
        "entries": [
            {"id": "base_suite", "path": "data/eval/base_suite.jsonl", "execution": "prepared_question", "rows": 1},
            {"id": "wrapper_suite", "path": "data/eval/wrapper_suite.jsonl", "execution": "prepared_question", "rows": 1},
        ],
    }
    catalog_file = tmp_path / CATALOG_PATH
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")

    registry = final_registry(catalog, root=tmp_path)
    registry["model_config"] = "configs/model_gemma4_e4b.yaml"

    # Build plan using real E4B config inside tmp_path (copy scorer files + patch controlled_inputs)
    import agronomy_agent.release_evaluation as evaluation

    for rel_file in (*evaluation.SCORER_FILES, evaluation.FINAL_SCORER_FILE):
        dest = tmp_path / rel_file
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / rel_file).read_bytes())

    orig_controlled = evaluation.controlled_inputs
    try:
        evaluation.controlled_inputs = lambda reg, root=ROOT: {}
        plan = build_plan(registry, profile="baseline", root=tmp_path, run_id="e4b-final-dry")
    finally:
        evaluation.controlled_inputs = orig_controlled

    plan, _ = apply_execution_overrides(
        plan, registry, raw_max_tokens=1280, deduplicate_questions=True
    )
    assert plan["suite_id"] == FINAL_SUITE_ID
    assert plan["model"]["id"] == "mlx-community/gemma-4-e4b-it-4bit"
    assert plan["model"]["revision"] == "475b9088d29754a3379866cf5aeb6b41acd313c2"
    assert plan["sampling"]["raw_model_max_tokens"] == 1280
    assert plan["sampling"]["max_tokens_by_arm"] == {"raw_model": 1280, "production_full": 640}
    dedup = plan["execution_deduplication"]
    # 2 suites * 1 row * 2 arms * 2 trials = 8 gross rows; wrapper_suite aliases base_suite -> 4 unique (50% savings)
    assert dedup["enabled"] is True
    assert dedup["gross_model_rows"] == 8
    assert dedup["unique_model_executions"] == 4
    assert dedup["deduplicated_alias_rows"] == 4
    assert dedup["estimated_gpu_savings_pct"] == pytest.approx(50.0)
    assert dedup["aliases_by_suite"] == {"wrapper_suite": 4}

    # Opt-out (--no-deduplicate-questions) keeps all 8 gross executions
    plan_no_dedup, _ = apply_execution_overrides(
        plan, registry, raw_max_tokens=1280, deduplicate_questions=False
    )
    assert plan_no_dedup["execution_deduplication"]["enabled"] is False
    assert plan_no_dedup["execution_deduplication"]["unique_model_executions"] == 8
    assert plan_no_dedup["execution_deduplication"]["deduplicated_alias_rows"] == 0
    assert plan_no_dedup["execution_deduplication"]["estimated_gpu_savings_pct"] == 0.0
