#!/usr/bin/env python3
"""Run the expandable release suite, retain every cell, and enforce its gates."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from agronomy_agent.release_evaluation import (
    DEFAULT_PROCESS_POLICY,
    DEFAULT_REGISTRY,
    FINAL_REGISTRY,
    PROCESS_POLICIES,
    build_plan,
    bind_controller_inputs,
    read_controller_inputs,
    read_stop_policy,
    bind_stop_policy,
    load_registry,
    write_new_json,
)  # noqa: E402
from agronomy_agent.release_eval_runner import (  # noqa: E402
    apply_execution_overrides,
    execute_worker,
    load_effective_registry,
    run_suite,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--registry", type=Path)
    scope.add_argument(
        "--final-suite", action="store_true",
        help="require the complete prepared question catalog after significant harness changes",
    )
    parser.add_argument(
        "--profile", choices=("ci", "smoke", "baseline", "release")
    )
    parser.add_argument("--run-id", default="evaluation")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--model-rubrics", type=Path)
    parser.add_argument("--model-policy", type=Path)
    parser.add_argument("--comparison-cohort")
    parser.add_argument("--stop-policy", type=Path)
    parser.add_argument(
        "--model-config",
        type=Path,
        default=None,
        help="Optional repo-relative model YAML override (e.g., configs/model_gemma4_e4b.yaml); defaults to registry model_config.",
    )
    parser.add_argument(
        "--raw-max-tokens",
        type=int,
        default=None,
        help="Optional max_tokens override for the raw_model arm (default: inherit registry max_tokens).",
    )
    parser.add_argument(
        "--deduplicate-questions",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Deduplicate byte-identical worker_case executions across overlapping suites (default: enabled for --final-suite or registries declaring deduplicate_questions=true, disabled otherwise).",
    )
    parser.add_argument(
        "--process-policy",
        choices=PROCESS_POLICIES,
        default=DEFAULT_PROCESS_POLICY,
        help="Worker process isolation policy (default: fresh_process_per_scenario; opt-in persistent_worker reuses read-only RAG/KG indexes with strict per-case state reset).",
    )
    parser.add_argument(
        "--parallel-slots",
        type=int,
        default=1,
        help="Concurrent llama-server slots (-np N) and worker threads (default: 1 for local/bit-exact runs; supports 4, 8, 12, 16 on Colab L4).",
    )
    parser.add_argument(
        "--reuse-raw-run",
        type=Path,
        default=None,
        help="Optional verified retained run directory whose matching completed raw_model observations are reused without re-running raw_model inference.",
    )
    parser.add_argument(
        "--mtp-draft",
        action="store_true",
        default=False,
        help="Opt in to speculative Gemma 4 MTP drafting during eval mode (disabled by default for vanilla deterministic eval).",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--worker-spec", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    registry_path = FINAL_REGISTRY if args.final_suite else args.registry or DEFAULT_REGISTRY
    profile = args.profile or ("baseline" if args.final_suite else "ci")
    if args.final_suite and (profile not in {"baseline", "release"} or args.limit is not None):
        parser.error("--final-suite requires baseline or release and accepts no case limit")
    if args.raw_max_tokens is not None and args.raw_max_tokens <= 0:
        parser.error("--raw-max-tokens must be a positive integer")
    if args.parallel_slots <= 0:
        parser.error("--parallel-slots must be a positive integer")
    deduplicate_questions = (
        True
        if args.final_suite and args.deduplicate_questions is None
        else args.deduplicate_questions
    )
    # Public/synthetic suite execution never inherits a private local overlay.
    # Canonical external envelopes require the explicit off sentinel too.
    os.environ["AGRONOMY_AGENT_PRIVATE_KNOWLEDGE"] = "0"
    os.environ.pop("AGRONOMY_AGENT_PRIVATE_KNOWLEDGE_MANIFEST", None)
    try:
        if args.worker_spec:
            if not args.worker_output:
                parser.error("worker output is required")
            try:
                result = execute_worker(json.loads(args.worker_spec.read_text()))
            except Exception as exc:
                result = {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "checks": [{"id": "worker_execution", "passed": False}],
                }
            write_new_json(args.worker_output, result)
            return 1 if result.get("status") in {"failed", "blocked"} else 0
        if args.dry_run:
            registry = load_effective_registry(
                registry_path, model_config_path=args.model_config
            )
            effective_deduplicate = (
                ("final_inventory" in registry or bool(registry.get("deduplicate_questions", False)))
                if deduplicate_questions is None
                else bool(deduplicate_questions)
            )
            plan = build_plan(
                registry,
                profile=profile,
                limit=args.limit,
                run_id=args.run_id,
                process_policy=args.process_policy,
                parallel_slots=args.parallel_slots,
            )
            plan = bind_controller_inputs(plan, read_controller_inputs(rubrics_path=args.model_rubrics, policy_path=args.model_policy), args.comparison_cohort)
            plan = bind_stop_policy(plan, read_stop_policy(args.stop_policy), registry["whole_run_timeout_seconds"])
            plan, _ = apply_execution_overrides(
                plan,
                registry,
                raw_max_tokens=args.raw_max_tokens,
                deduplicate_questions=effective_deduplicate,
                process_policy=args.process_policy,
                parallel_slots=args.parallel_slots,
                allow_mtp_in_eval=bool(args.mtp_draft),
            )
            if "external_generation" in registry:
                from agronomy_agent.release_eval_external import read_external_inputs, validate_external_plan
                external = read_external_inputs(registry["external_generation"], ROOT)
                plan["external_admission"] = validate_external_plan(external, plan)
            print(
                json.dumps(
                    {
                        key: plan[key]
                        for key in (
                            "schema_version",
                            "suite_id",
                            "profile",
                            "counts",
                            "sampling",
                            "execution_policy",
                            "source",
                            "model",
                            *(["execution_deduplication"] if "execution_deduplication" in plan else []),
                            *(["external_admission"] if "external_admission" in plan else []),
                            *(["bounded_stop_policy"] if "bounded_stop_policy" in plan else []),
                            *(["final_inventory", "suites"] if "final_inventory" in plan else []),
                        )
                    },
                    indent=2,
                )
            )
            return 0
        if not args.output_dir:
            parser.error("--output-dir is required for retained execution")
        result = run_suite(
            registry_path=registry_path,
            profile=profile,
            output_dir=args.output_dir,
            run_id=args.run_id,
            resume=args.resume,
            limit=args.limit,
            reference_path=args.reference,
            reviews_path=args.reviews,
            model_rubrics_path=args.model_rubrics,
            model_policy_path=args.model_policy,
            comparison_cohort=args.comparison_cohort,
            stop_policy_path=args.stop_policy,
            raw_max_tokens=args.raw_max_tokens,
            deduplicate_questions=deduplicate_questions,
            model_config_path=args.model_config,
            process_policy=args.process_policy,
            parallel_slots=args.parallel_slots,
            reuse_raw_run=args.reuse_raw_run,
            allow_mtp_in_eval=bool(args.mtp_draft),
        )
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "domain_status": result["domain_status"],
                    "counts": result["counts"],
                    "report": str(args.output_dir / "report.json"),
                    **({"execution_deduplication": result["execution_deduplication"]}
                       if "execution_deduplication" in result else {}),
                    **({"final_suite_coverage": result["final_suite_coverage"]}
                       if "final_suite_coverage" in result else {}),
                }
            )
        )
        return 0 if result["status"] in {"engineering_pass", "smoke_complete"} else 1
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        parser.exit(2, f"release evaluation rejected: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
