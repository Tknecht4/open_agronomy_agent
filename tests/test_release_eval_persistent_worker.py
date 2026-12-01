"""Tests for opt-in persistent_worker process policy and Core 608 Agronomy Cohort registry."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agronomy_agent.release_eval_executor import (
    execute_persistent_worker_spec,
)
from agronomy_agent.release_eval_reanalysis import read_completed_run
from agronomy_agent.release_eval_runner import (
    _PersistentWorkerPool,
    apply_execution_overrides,
    load_effective_registry,
    run_suite,
    verify_retention,
)
from agronomy_agent.release_evaluation import (
    DEFAULT_PROCESS_POLICY,
    DEFAULT_REGISTRY,
    ROOT,
    build_plan,
    load_registry,
    validate_process_policy,
)

CORE_608_REGISTRY = ROOT / "configs/release_evaluation_core_608_v1.json"


def _write_mini_registry(tmp_path: Path, cases: list[dict]) -> dict:
    base = json.loads(DEFAULT_REGISTRY.read_text(encoding="utf-8"))
    suite_path = tmp_path / "mini_suite.jsonl"
    suite_path.write_text(
        "".join(json.dumps(row) + "\n" for row in cases), encoding="utf-8"
    )
    return {
        **base,
        "arms": ["raw_model", "production_full"],
        "profiles": {
            **base["profiles"],
            "ci": {"backend": "mock", "trials": 1, "performance_repeats": 1},
        },
        "suites": [
            {
                "id": "mini_suite",
                "path": str(suite_path),
                "format": "scenario",
                "profiles": ["ci"],
                "exposure": "exposed_development",
                "required": True,
            }
        ],
    }


def _patch_registry(monkeypatch, tmp_path: Path, registry: dict) -> None:
    import agronomy_agent.release_eval_runner as runner
    import agronomy_agent.release_evaluation as evaluation

    orig_checked = runner.checked_path

    def _checked(root, value):
        p = Path(value)
        if p.is_absolute() and p.is_relative_to(tmp_path):
            return p
        return orig_checked(root, value)

    monkeypatch.setattr(evaluation, "checked_path", _checked)
    monkeypatch.setattr(runner, "checked_path", _checked)
    monkeypatch.setattr(runner, "load_registry", lambda path, root=ROOT: dict(registry))

    orig_subprocess_cell = runner._subprocess_cell

    def _fast_components(spec, *, timeout):
        if spec["kind"] != "product":
            return {
                "component": spec["kind"],
                "status": "pass",
                "checks": [],
                "metrics": {},
            }
        return orig_subprocess_cell(spec, timeout=timeout)

    monkeypatch.setattr(runner, "_subprocess_cell", _fast_components)


def test_default_process_policy_remains_fresh_process_per_scenario():
    registry = load_registry(DEFAULT_REGISTRY)
    plan = build_plan(registry, profile="ci", run_id="default-policy")
    assert DEFAULT_PROCESS_POLICY == "fresh_process_per_scenario"
    assert plan["sampling"]["process_policy"] == "fresh_process_per_scenario"
    assert plan["execution_policy"]["process_policy"] == "fresh_process_per_scenario"
    assert plan["execution_policy"]["prompt_cache_enabled"] is False
    assert plan["execution_policy"]["seed"] == 42

    with pytest.raises(ValueError, match="process_policy"):
        validate_process_policy("invalid_policy")


def test_persistent_worker_reuses_pid_produces_identical_outputs_and_records_honest_policy(
    tmp_path, monkeypatch
):
    cases = [
        {
            "case_id": "pw_calc_01",
            "scenario_family": "unit_conversion",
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
            "case_id": "pw_concept_02",
            "scenario_family": "crop_rotation",
            "lane": "agronomy",
            "question": "Explain why crop rotation helps break disease cycles.",
            "field_context": {"crop": "canola"},
            "assertions": {},
            "review_required": True,
        },
        {
            "case_id": "pw_fault_03",
            "scenario_family": "backend_faults",
            "lane": "harness",
            "question": "Explain crop rotation.",
            "field_context": {},
            "assertions": {
                "fault_expected": True,
                "recovery_expected": False,
                "generation_origin": "analysis_unavailable_fallback",
            },
            "synthetic_fault": {"kind": "backend_unavailable", "fail_calls": 1},
            "review_required": False,
        },
    ]
    registry = _write_mini_registry(tmp_path, cases)
    _patch_registry(monkeypatch, tmp_path, registry)

    out_fresh = tmp_path / "run-fresh"
    out_persistent = tmp_path / "run-persistent"

    report_fresh = run_suite(
        registry_path=DEFAULT_REGISTRY,
        profile="ci",
        output_dir=out_fresh,
        run_id="equiv-fresh",
        process_policy="fresh_process_per_scenario",
    )
    report_persistent = run_suite(
        registry_path=DEFAULT_REGISTRY,
        profile="ci",
        output_dir=out_persistent,
        run_id="equiv-persistent",
        process_policy="persistent_worker",
    )

    # Honest policy recording in plan.json and report.json (never spoofed!)
    plan_persistent = json.loads((out_persistent / "plan.json").read_text())
    assert plan_persistent["execution_policy"]["process_policy"] == "persistent_worker"
    assert plan_persistent["sampling"]["process_policy"] == "persistent_worker"
    assert report_persistent["execution_policy"]["process_policy"] == "persistent_worker"
    assert report_fresh["execution_policy"]["process_policy"] == "fresh_process_per_scenario"

    # Full retention & reanalysis verification
    fresh_run = read_completed_run(out_fresh)
    persistent_run = read_completed_run(out_persistent)
    verify_retention(out_persistent)

    fresh_by_key = {(r["case_id"], r["arm_id"]): r for r in fresh_run["observations"]}
    pers_by_key = {
        (r["case_id"], r["arm_id"]): r for r in persistent_run["observations"]
    }
    assert set(fresh_by_key) == set(pers_by_key)

    # Bit-exact answer & check equivalence across all scenarios and arms!
    for key in sorted(fresh_by_key):
        f_row, p_row = fresh_by_key[key], pers_by_key[key]
        assert p_row["status"] == f_row["status"]
        assert p_row["answer_sha256"] == f_row["answer_sha256"]
        assert p_row["execution_metadata"]["process_policy"] == "persistent_worker"
        assert p_row["execution_metadata"]["prompt_cache_enabled"] is False
        assert p_row["execution_metadata"]["seed"] == 42
        assert f_row["execution_metadata"]["process_policy"] == "fresh_process_per_scenario"
        assert [
            (c["id"], c["passed"]) for c in p_row["checks"]
        ] == [(c["id"], c["passed"]) for c in f_row["checks"]]

    # Verify persistent worker reused PID across non-fault cells and created isolated DBs/sessions
    normal_rows = [
        r for (cid, _), r in pers_by_key.items() if cid != "pw_fault_03"
    ]
    normal_pids = {r["execution_metadata"]["worker_pid"] for r in normal_rows}
    # At most 2 PIDs even if fault case occurred in the middle of the shuffled order
    assert len(normal_pids) < len(normal_rows)
    assert len({r["session_id"] for r in persistent_run["observations"]}) == len(
        persistent_run["observations"]
    )
    assert len({r["artifact_dir"] for r in persistent_run["observations"]}) == len(
        persistent_run["observations"]
    )

    # Resume refuses switching process_policy
    with pytest.raises(ValueError, match="resume identity differs"):
        run_suite(
            registry_path=DEFAULT_REGISTRY,
            profile="ci",
            output_dir=out_persistent,
            run_id="equiv-persistent",
            resume=True,
            process_policy="fresh_process_per_scenario",
        )


def test_persistent_worker_enforces_controller_isolation_and_prompt_cache_off(tmp_path):
    model_cfg = tmp_path / "model.yaml"
    base_model = yaml.safe_load((ROOT / "configs/model.yaml").read_text())
    model_cfg.write_text(
        yaml.safe_dump({**base_model, "prompt_cache_enabled": False, "seed": 42}),
        encoding="utf-8",
    )
    rag_cfg = ROOT / "configs/rag.yaml"

    leaked_case = {
        "case_id": "gold_leak",
        "scenario_family": "isolation",
        "lane": "agronomy",
        "question": "Explain soil texture.",
        "field_context": {},
        "assertions": {},
        "review_required": True,
        "reference_answer": "MUST NEVER REACH WORKER",
    }
    spec = {
        "kind": "product",
        "directory": str(tmp_path / "cell-leak"),
        "cell": {
            "observation_id": "obs-leak",
            "arm_id": "production_full",
            "trial_id": "trial-001",
            "backend": "mock",
        },
        "case": leaked_case,
        "model_config": str(model_cfg),
        "rag_config": str(rag_cfg),
        "max_tokens": 640,
    }
    with pytest.raises(ValueError, match="non-allowlisted|gold"):
        execute_persistent_worker_spec(spec)

    # Prompt cache enabled must be rejected
    bad_model_cfg = tmp_path / "model-cache-on.yaml"
    bad_model_cfg.write_text(
        yaml.safe_dump({**base_model, "prompt_cache_enabled": True, "seed": 42}),
        encoding="utf-8",
    )
    clean_case = {k: v for k, v in leaked_case.items() if k != "reference_answer"}
    with pytest.raises(ValueError, match="prompt_cache_enabled=False"):
        execute_persistent_worker_spec(
            {**spec, "case": clean_case, "model_config": str(bad_model_cfg)}
        )


def test_persistent_worker_pool_recovers_from_crash_and_timeout(tmp_path):
    # Fake worker script: crashes on case_id=="crash_me", hangs on "hang_me", succeeds otherwise
    fake_worker = tmp_path / "fake_worker.py"
    fake_worker.write_text(
        """
import json, os, sys, time
from pathlib import Path
for line in sys.stdin:
    req = json.loads(line)
    if req.get("cmd") == "shutdown":
        print(json.dumps({"status": "shutdown_ack"}), flush=True)
        sys.exit(0)
    cid = req["spec"]["case"]["case_id"]
    if cid == "crash_me":
        os._exit(139)
    if cid == "hang_me":
        time.sleep(30)
    res = {
        "status": "completed",
        "case_id": cid,
        "checks": [],
        "execution_metadata": {
            "process_policy": "persistent_worker",
            "worker_pid": os.getpid(),
        },
    }
    out = Path(req["spec"]["directory"]) / "worker-result.json"
    out.write_text(json.dumps(res), encoding="utf-8")
    print(json.dumps({"request_id": req["request_id"], "exit_code": 0, "result": res}), flush=True)
""",
        encoding="utf-8",
    )

    def _make_spec(obs_id: str, case_id: str) -> dict:
        return {
            "kind": "product",
            "directory": str(tmp_path / "cells" / obs_id),
            "cell": {
                "observation_id": obs_id,
                "arm_id": "production_full",
                "trial_id": "trial-001",
                "backend": "mock",
            },
            "case": {"case_id": case_id},
            "model_config": str(tmp_path / "m.yaml"),
            "rag_config": str(tmp_path / "r.yaml"),
            "max_tokens": 640,
        }

    pool = _PersistentWorkerPool(
        tmp_path, worker_argv=[sys.executable, str(fake_worker)]
    )
    try:
        r1 = pool.execute(_make_spec("obs-1", "ok_1"), timeout=5.0)
        r2 = pool.execute(_make_spec("obs-2", "ok_2"), timeout=5.0)
        assert r1["status"] == "completed" and r2["status"] == "completed"
        pid1 = r1["execution_metadata"]["worker_pid"]
        assert r2["execution_metadata"]["worker_pid"] == pid1

        # Crash mid-cell -> fails cleanly and respawns fresh PID for obs-4
        r3 = pool.execute(_make_spec("obs-3", "crash_me"), timeout=5.0)
        assert r3["status"] == "failed"
        assert r3["worker_disposition"] == "worker_exited"

        r4 = pool.execute(_make_spec("obs-4", "ok_4"), timeout=5.0)
        assert r4["status"] == "completed"
        pid2 = r4["execution_metadata"]["worker_pid"]
        assert pid2 != pid1

        # Hang mid-cell -> per-cell timeout terminates hung worker and respawns fresh PID for obs-6
        r5 = pool.execute(_make_spec("obs-5", "hang_me"), timeout=0.3)
        assert r5["status"] == "failed"
        assert r5["worker_exit_code"] == 124
        assert r5["worker_disposition"] == "timeout"

        r6 = pool.execute(_make_spec("obs-6", "ok_6"), timeout=5.0)
        assert r6["status"] == "completed"
        pid3 = r6["execution_metadata"]["worker_pid"]
        assert pid3 not in {pid1, pid2}
    finally:
        pool.close()
    assert not pool._workers


def test_core_608_registry_dry_run_for_e2b_and_e4b(tmp_path: Path):
    raw_registry = json.loads(CORE_608_REGISTRY.read_text(encoding="utf-8"))
    assert raw_registry["suite_id"] == "open_agronomy_core_608_v1"
    assert raw_registry["deduplicate_questions"] is True
    assert [s["id"] for s in raw_registry["suites"]] == [
        "release_harness_v2",
        "successor_development",
        "scientific_reference",
        "cca_repaired_reference",
        "refusal_crop_scope_regressions",
    ]
    assert raw_registry["arms"] == ["raw_model", "production_full"]
    assert raw_registry["profiles"]["release"]["trials"] == 2

    missing_inputs = [
        suite["path"]
        for suite in raw_registry["suites"]
        if not (ROOT / suite["path"]).is_file()
    ]
    if missing_inputs:
        # Clean checkouts omit gitignored private prepared evaluation inputs under outputs/.
        # Verify the canonical registry fails closed when private inputs are absent, then
        # exercise the full E2B/E4B dry-run CLI against the checked-in suite subset.
        with pytest.raises(ValueError, match="missing or escaped registry input"):
            load_registry(CORE_608_REGISTRY)
        available_suites = [
            suite
            for suite in raw_registry["suites"]
            if (ROOT / suite["path"]).is_file()
        ]
        assert available_suites, "expected checked-in suites in CORE_608_REGISTRY"
        registry_path = tmp_path / "core_608_checked_in_subset.json"
        registry_path.write_text(
            json.dumps({**raw_registry, "suites": available_suites}),
            encoding="utf-8",
        )
        load_registry(registry_path)
    else:
        registry_path = CORE_608_REGISTRY
        load_registry(registry_path)

    for model_cfg_arg, expected_model_id in (
        ([], "gemma-4-e2b-it"),
        (
            ["--model-config", "configs/model_gemma4_e4b.yaml"],
            "gemma-4-e4b-it",
        ),
    ):
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/run_release_evaluation.py"),
                "--registry",
                str(registry_path),
                "--profile",
                "release",
                "--process-policy",
                "persistent_worker",
                "--raw-max-tokens",
                "1280",
                "--dry-run",
                *model_cfg_arg,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        dry = json.loads(proc.stdout)
        assert dry["suite_id"] == "open_agronomy_core_608_v1"
        assert dry["model"]["id"] == expected_model_id
        assert dry["execution_policy"]["process_policy"] == "persistent_worker"
        assert dry["sampling"]["process_policy"] == "persistent_worker"
        assert dry["sampling"]["raw_model_max_tokens"] == 1280
        assert dry["execution_deduplication"]["enabled"] is True
        if missing_inputs:
            assert dry["counts"]["cases"] > 0
            assert dry["counts"]["observations"] == dry["counts"]["cases"] * 4
            assert dry["execution_deduplication"]["gross_model_rows"] == dry["counts"]["observations"]
            assert dry["execution_deduplication"]["unique_model_executions"] <= dry["counts"]["observations"]
        else:
            assert dry["counts"]["cases"] == 608
            assert dry["counts"]["observations"] == 2432
            assert dry["execution_deduplication"]["gross_model_rows"] == 2432
            assert dry["execution_deduplication"]["unique_model_executions"] == 2420
            assert dry["execution_deduplication"]["deduplicated_alias_rows"] == 12


def test_persistent_worker_resume_completes_cleanly_and_passes_retention(
    tmp_path, monkeypatch
):
    import agronomy_agent.release_eval_runner as runner

    cases = [
        {
            "case_id": f"resume_case_{i}",
            "scenario_family": "crop_rotation",
            "lane": "agronomy",
            "question": f"Explain crop rotation principle {i}.",
            "field_context": {},
            "assertions": {},
            "review_required": True,
        }
        for i in range(1, 4)
    ]
    registry = _write_mini_registry(tmp_path, cases)
    _patch_registry(monkeypatch, tmp_path, registry)

    out_dir = tmp_path / "run-resume"
    orig_execute = runner._PersistentWorkerPool.execute
    calls = {"count": 0}

    def _interrupt_after_two(self, spec, *, timeout):
        calls["count"] += 1
        if calls["count"] == 3:
            raise KeyboardInterrupt("simulated mid-run interruption")
        return orig_execute(self, spec, timeout=timeout)

    monkeypatch.setattr(runner._PersistentWorkerPool, "execute", _interrupt_after_two)
    with pytest.raises(KeyboardInterrupt):
        run_suite(
            registry_path=DEFAULT_REGISTRY,
            profile="ci",
            output_dir=out_dir,
            run_id="pw-resume",
            process_policy="persistent_worker",
        )
    # 2 observations persisted before interruption
    assert len((out_dir / "observations.jsonl").read_text().splitlines()) == 2
    assert not (out_dir / "report.json").exists()

    # Resume cleanly with persistent_worker -> finishes remaining 4 observations
    monkeypatch.setattr(runner._PersistentWorkerPool, "execute", orig_execute)
    report = run_suite(
        registry_path=DEFAULT_REGISTRY,
        profile="ci",
        output_dir=out_dir,
        run_id="pw-resume",
        resume=True,
        process_policy="persistent_worker",
    )
    assert report["counts"]["observed"] == 6
    assert report["execution_policy"]["process_policy"] == "persistent_worker"
    completed = read_completed_run(out_dir)
    verify_retention(out_dir)
    assert len(completed["observations"]) == 6
    # Worker log files from both attempts exist without collision
    worker_logs = sorted((out_dir / "workers").glob("worker-*.log"))
    assert len(worker_logs) >= 2
