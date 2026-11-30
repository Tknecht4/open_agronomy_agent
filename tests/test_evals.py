import json
import os
import re
from pathlib import Path

import pytest

from agronomy_agent.agent import AgentContext, format_answer_for_output_contract, generate_answer
from agronomy_agent.agent import OpenAICompatibleGenerator
from agronomy_agent.agno_runtime.local_index import RetrievedDoc
from agronomy_agent.evidence_handshake import EvidenceHandshake
from agronomy_agent.router import QueryRoute
from agronomy_agent.evals import (
    DEFAULT_RAG_CONFIG,
    aggregate,
    answer_profile_environment,
    build_parser,
    build_eval_generators,
    build_eval_field_context,
    build_implementation_identity,
    build_rag_artifact_identity,
    contains,
    enrich_eval_metadata_with_expected_source_trace,
    eval_question,
    forbidden_contains,
    load_partial_outputs,
    is_local_model_endpoint,
    run_eval,
    parse_multiple_choice_answer,
    score_item,
    score_item_agribench_proxy,
    score_item_multiple_choice,
    score_item_numeric,
    score_item_reference_answer,
    validate_eval_item,
    validate_resume_identity,
    validate_resume_prefix,
)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:8080/v1",
        "http://127.42.0.1:8080/v1",
        "http://[::1]:8080/v1",
        "unix:///tmp/model.sock",
    ],
)
def test_local_model_endpoint_accepts_only_loopback_or_unix(endpoint: str) -> None:
    assert is_local_model_endpoint(endpoint) is True


@pytest.mark.parametrize(
    "endpoint",
    ["https://models.example/v1", "http://10.0.0.7:8080/v1", "not-a-url"],
)
def test_local_model_endpoint_rejects_external_or_ambiguous_hosts(endpoint: str) -> None:
    assert is_local_model_endpoint(endpoint) is False


def test_internal_eval_rejects_non_loopback_model_endpoint_before_generation(
    tmp_path: Path,
) -> None:
    suite = tmp_path / "suite.jsonl"
    suite.write_text(
        json.dumps(
            {
                "eval_id": "internal-1",
                "task_family": "internal",
                "question": "What should be checked?",
                "evaluation_partition": "internal",
                "required_patterns": [],
                "forbidden_patterns": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    model_config = tmp_path / "model.yaml"
    model_config.write_text("model_id: fixture/model\nmax_tokens: 32\n", encoding="utf-8")
    args = build_parser().parse_args(
        [
            "--mode",
            "baseline",
            "--suite",
            str(suite),
            "--model-config",
            str(model_config),
            "--output-dir",
            str(tmp_path / "outputs"),
            "--model-base-url",
            "https://models.example/v1",
            "--private-knowledge-policy",
            "disabled",
            "--mock",
        ]
    )
    with pytest.raises(ValueError, match="non-loopback --model-base-url"):
        run_eval(args)


def test_eval_field_context_normalizes_legacy_canadian_aliases() -> None:
    context = build_eval_field_context(
        {
            "eval_id": "legacy-context",
            "field_context": {"province": "Manitoba", "crop": "canola"},
        }
    )

    assert context["province_state"] == "Manitoba"
    assert context["crop_current"] == "canola"


def test_numeric_agronomic_calculation_requires_value_and_unit_contract() -> None:
    item = {
        "reference_numeric": 120.0,
        "reference_unit": "L/ha",
        "unit_aliases": ["L ha-1"],
        "absolute_tolerance": 1.0,
    }

    score = score_item_numeric("The calibrated output is 120 L/ha.", item)

    assert score["score"] == 100.0
    assert score["parsed_value"] == 120.0
    assert score["metric_role"] == "objective_agronomic_calculation_accuracy"


@pytest.mark.parametrize(
    (
        "eval_id",
        "reference",
        "tolerance",
        "product_alias",
        "calculation_contract",
        "output",
    ),
    [
        (
            "ca_calc_urea_03",
            217.4,
            1.0,
            "kg urea/ha",
            "target_N_kg_ha / 0.46",
            "Using 100 kg N/ha and 46% N, the calculator returns 217.391 kg product/ha.",
        ),
        (
            "ca_calc_map_04",
            86.5,
            0.8,
            "kg MAP/ha",
            "target_P2O5_kg_ha / 0.52",
            "Using 45 kg P2O5/ha and 52% P2O5, the calculator returns 86.538 kg product/ha.",
        ),
    ],
)
def test_post_rc3_numeric_scorer_accepts_generic_fertilizer_product_rate_unit(
    eval_id: str,
    reference: float,
    tolerance: float,
    product_alias: str,
    calculation_contract: str,
    output: str,
) -> None:
    """Future scoring fixes the RC3 parser defect without rescoring frozen artifacts."""

    item = {
        "eval_id": eval_id,
        "task_family": "fertilizer_calculation",
        "reference_numeric": reference,
        "reference_unit": "kg/ha",
        "unit_aliases": [product_alias, "kg ha-1", "kg ha⁻¹"],
        "absolute_tolerance": tolerance,
        "calculation_contract": calculation_contract,
    }

    score = score_item_numeric(output, item)

    assert score["score"] == 100.0
    assert score["parse_valid"] is True
    assert score["parsed_value"] == pytest.approx(reference, abs=tolerance)


@pytest.mark.parametrize(
    "item",
    [
        {
            "eval_id": "seeding-control",
            "task_family": "seeding_calculation",
            "reference_numeric": 122.8,
            "reference_unit": "kg/ha",
            "unit_aliases": ["kg ha-1", "kg ha⁻¹"],
            "absolute_tolerance": 1.3,
            "calculation_contract": (
                "target_plants_per_m2 * TKW_g / "
                "(germination_fraction * survival_fraction * 100)"
            ),
        },
        {
            "eval_id": "nutrient-mass-control",
            "task_family": "fertilizer_calculation",
            "reference_numeric": 51.0,
            "reference_unit": "kg N/ha",
            "unit_aliases": ["kg N ha-1", "kg N ha⁻¹"],
            "absolute_tolerance": 0.3,
            "calculation_contract": "product_rate_kg_ha * 0.34",
        },
        {
            "eval_id": "unqualified-fertilizer-rate-control",
            "task_family": "fertilizer_calculation",
            "reference_numeric": 51.0,
            "reference_unit": "kg/ha",
            "unit_aliases": ["kg ha-1", "kg ha⁻¹"],
            "absolute_tolerance": 0.3,
            "calculation_contract": "target_N_kg_ha / 0.34",
        },
    ],
)
def test_post_rc3_generic_product_rate_alias_does_not_broaden_other_unit_contracts(
    item: dict,
) -> None:
    score = score_item_numeric(
        "Inputs 150 and 34 produce a final value of 51.0 kg product/ha.",
        item,
    )

    assert score["score"] == 0.0
    assert score["parse_valid"] is False
    assert score["parsed_value"] is None


def test_eval_run_writes_hash_bound_identity_manifest(tmp_path: Path) -> None:
    suite = tmp_path / "suite.jsonl"
    suite.write_text(
        json.dumps(
            {
                "eval_id": "identity-1",
                "task_family": "identity",
                "question": "What field evidence is needed?",
                "required_patterns": [],
                "forbidden_patterns": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    model_config = tmp_path / "model.yaml"
    model_config.write_text("model_id: mock\nmax_tokens: 32\n", encoding="utf-8")
    output_dir = tmp_path / "runs"
    args = build_parser().parse_args(
        [
            "--mode",
            "baseline",
            "--suite",
            str(suite),
            "--output-dir",
            str(output_dir),
            "--model-config",
            str(model_config),
            "--mock",
        ]
    )

    assert run_eval(args) == 0

    run_dir = next(output_dir.iterdir())
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    output = json.loads((run_dir / "outputs.jsonl").read_text(encoding="utf-8"))
    assert len(manifest["suite_sha256"]) == 64
    assert len(manifest["model_config_sha256"]) == 64
    assert len(manifest["runner_sha256"]) == 64
    assert len(manifest["command_sha256"]) == 64
    assert len(manifest["outputs_sha256"]) == 64
    assert output["run_identity_sha256"] == manifest["run_identity_sha256"]
    assert summary["outputs_sha256"] == manifest["outputs_sha256"]


def test_eval_cli_defaults_to_active_master_rag_configuration() -> None:
    args = build_parser().parse_args(["--mode", "agronomic_rag"])

    assert DEFAULT_RAG_CONFIG == "configs/rag.yaml"
    assert args.rag_config == DEFAULT_RAG_CONFIG


def test_rag_artifact_identity_binds_corpus_graph_and_policy_bytes(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.jsonl"
    graph = tmp_path / "graph.json"
    policy = tmp_path / "policy.json"
    corpus.write_text('{"doc_id":"one"}\n', encoding="utf-8")
    graph.write_text('{"nodes":[]}\n', encoding="utf-8")
    policy.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.runtime_corpus_policy.v1",
                "default_eligibility": "quarantined",
                "corpora": [
                    {
                        "path": str(corpus),
                        "runtime_eligibility": "context_only",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class Resources:
        rag_config = {
            "retrieval": {
                "corpus_paths": [str(corpus)],
                "graph_paths": [str(graph)],
                "corpus_policy_manifest": str(policy),
            }
        }

    records = build_rag_artifact_identity(Resources())

    assert [record["kind"] for record in records] == ["corpus", "graph", "corpus_policy"]
    assert all(len(record["sha256"]) == 64 for record in records)
    assert all(record["size"] > 0 for record in records)


def test_rag_artifact_identity_excludes_quarantined_missing_corpora(tmp_path: Path) -> None:
    admitted = tmp_path / "admitted.jsonl"
    quarantined = tmp_path / "not-redistributed.jsonl"
    graph = tmp_path / "graph.json"
    policy = tmp_path / "policy.json"
    admitted.write_text('{"doc_id":"one"}\n', encoding="utf-8")
    graph.write_text('{"nodes":[]}\n', encoding="utf-8")
    policy.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.runtime_corpus_policy.v1",
                "default_eligibility": "quarantined",
                "corpora": [
                    {
                        "path": str(admitted),
                        "runtime_eligibility": "context_only",
                    },
                    {
                        "path": str(quarantined),
                        "runtime_eligibility": "quarantined",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    class Resources:
        rag_config = {
            "retrieval": {
                "corpus_paths": [str(admitted), str(quarantined)],
                "graph_paths": [str(graph)],
                "corpus_policy_manifest": str(policy),
            }
        }

    records = build_rag_artifact_identity(Resources())

    assert [record["path"] for record in records] == [
        str(admitted),
        str(graph),
        str(policy),
    ]


def test_rag_artifact_identity_binds_every_on_demand_release_byte(tmp_path: Path) -> None:
    release = tmp_path / "us-release"
    shard = release / "shards" / "nrcs-0001.jsonl"
    index = release / "bm25_statistics_index.json"
    manifest = release / "store_manifest.json"
    shard.parent.mkdir(parents=True)
    shard.write_text('{"doc_id":"us-1"}\n', encoding="utf-8")
    index.write_text('{"document_count":1}\n', encoding="utf-8")
    manifest.write_text(
        json.dumps(
            {
                "bm25_statistics_index": {"path": "bm25_statistics_index.json"},
                "shards": [{"path": "shards/nrcs-0001.jsonl"}],
            }
        ),
        encoding="utf-8",
    )

    class Resources:
        rag_config = {
            "retrieval": {
                "on_demand_corpus_releases": [{"manifest_path": str(manifest)}],
            }
        }

    records = build_rag_artifact_identity(Resources())

    assert [record["kind"] for record in records] == [
        "on_demand_manifest",
        "on_demand_bm25_statistics",
        "on_demand_shard",
    ]
    assert [Path(record["path"]).resolve() for record in records] == [
        manifest.resolve(),
        index.resolve(),
        shard.resolve(),
    ]


def test_rag_artifact_identity_uses_portable_paths_for_repo_on_demand_release() -> None:
    class Resources:
        rag_config = {
            "retrieval": {
                "on_demand_corpus_releases": [
                    {"manifest_path": "data/derived/rag/offline_agronomy/us_nrcs/store_manifest.json"}
                ],
            }
        }

    records = build_rag_artifact_identity(Resources())

    assert all(not Path(str(record["path"])).is_absolute() for record in records)
    assert records[0]["path"] == "data/derived/rag/offline_agronomy/us_nrcs/store_manifest.json"


def test_rag_artifact_identity_rejects_missing_admitted_corpus(tmp_path: Path) -> None:
    admitted = tmp_path / "missing-admitted.jsonl"
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.runtime_corpus_policy.v1",
                "default_eligibility": "quarantined",
                "corpora": [
                    {
                        "path": str(admitted),
                        "runtime_eligibility": "context_only",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class Resources:
        rag_config = {
            "retrieval": {
                "corpus_paths": [str(admitted)],
                "corpus_policy_manifest": str(policy),
            }
        }

    with pytest.raises(FileNotFoundError, match="configured RAG corpus artifact is missing"):
        build_rag_artifact_identity(Resources())


def test_implementation_identity_binds_the_agent_source_tree() -> None:
    identity = build_implementation_identity()

    assert identity["scope"] == ["src/agronomy_agent/**/*.py", "scripts/run_eval.py"]
    assert identity["file_count"] > 20
    assert len(identity["sha256"]) == 64


def test_eval_can_use_the_same_openai_compatible_host_as_the_container() -> None:
    args = build_parser().parse_args(
        [
            "--mode",
            "agronomic_rag",
            "--model",
            "mlx-community/gemma-4-e2b-it-4bit",
            "--model-base-url",
            "http://127.0.0.1:8081/v1",
            "--request-model-id",
            "default_model",
            "--max-tokens",
            "512",
        ]
    )
    model_cfg = {
        "temperature": 0.0,
        "top_p": 0.9,
        "top_k": 0,
        "answer_verification": {"enabled": True, "max_tokens": 180},
    }

    generator, verifier, model_id, backend, request_model_id = build_eval_generators(args, model_cfg)

    assert isinstance(generator, OpenAICompatibleGenerator)
    assert isinstance(verifier, OpenAICompatibleGenerator)
    assert generator.endpoint == "http://127.0.0.1:8081/v1/chat/completions"
    assert generator.max_tokens == 512
    assert verifier.max_tokens == 180
    assert model_id == "mlx-community/gemma-4-e2b-it-4bit"
    assert backend == "openai_compatible_http"
    assert request_model_id == "default_model"


def test_eval_can_use_chatgpt_authenticated_codex_app_server(monkeypatch) -> None:
    created: list[dict[str, object]] = []

    class FakeAppServerGenerator:
        def __init__(self, **kwargs: object) -> None:
            created.append(dict(kwargs))

    monkeypatch.setattr("agronomy_agent.evals.CodexAppServerGenerator", FakeAppServerGenerator)
    args = build_parser().parse_args(
        [
            "--mode",
            "baseline",
            "--model",
            "gpt-5.6-luna",
            "--codex-app-server",
            "--reasoning-effort",
            "high",
            "--egress-authorization",
            "/tmp/fixture-egress.json",
            "--benchmark-id",
            "fixture-benchmark",
            "--private-knowledge-policy",
            "disabled",
        ]
    )
    model_cfg = {"answer_verification": {"enabled": False}}
    artifact_contract = {"schema_version": "fixture", "sha256": "b" * 64}
    suite_case_contract = {"schema_version": "fixture", "sha256": "c" * 64}
    static_prompt_contract = {"schema_version": "fixture", "sha256": "e" * 64}

    generator, verifier, model_id, backend, request_model_id = build_eval_generators(
        args,
        model_cfg,
        benchmark_suite_sha256="a" * 64,
        egress_artifact_contract=artifact_contract,
        suite_case_contract=suite_case_contract,
        static_prompt_contract=static_prompt_contract,
        model_config_sha256="d" * 64,
    )

    assert isinstance(generator, FakeAppServerGenerator)
    assert verifier is None
    assert created == [
        {
            "model_id": "gpt-5.6-luna",
            "reasoning_effort": "high",
            "timeout_seconds": 360.0,
            "egress_authorization": "/tmp/fixture-egress.json",
            "benchmark_id": "fixture-benchmark",
            "benchmark_suite_sha256": "a" * 64,
            "benchmark_arm": "baseline",
            "egress_artifact_contract": artifact_contract,
            "suite_case_contract": suite_case_contract,
            "static_prompt_contract": static_prompt_contract,
            "model_config_sha256": "d" * 64,
            "egress_phase": "candidate_generation",
        }
    ]
    assert model_id == "gpt-5.6-luna"
    assert backend == "codex_app_server_chatgpt_auth"
    assert request_model_id == "gpt-5.6-luna"


def test_codex_app_server_verifier_uses_the_verification_egress_phase(monkeypatch) -> None:
    created: list[dict[str, object]] = []

    class FakeAppServerGenerator:
        def __init__(self, **kwargs: object) -> None:
            created.append(dict(kwargs))

    monkeypatch.setattr("agronomy_agent.evals.CodexAppServerGenerator", FakeAppServerGenerator)
    args = build_parser().parse_args(
        [
            "--mode",
            "agronomic_rag",
            "--model",
            "gpt-5.6-luna",
            "--codex-app-server",
            "--egress-authorization",
            "/tmp/fixture-egress.json",
            "--benchmark-id",
            "fixture-benchmark",
            "--private-knowledge-policy",
            "disabled",
        ]
    )
    contract = {"schema_version": "fixture", "sha256": "b" * 64}
    suite_case_contract = {"schema_version": "fixture", "sha256": "c" * 64}
    static_prompt_contract = {"schema_version": "fixture", "sha256": "e" * 64}

    generator, verifier, *_ = build_eval_generators(
        args,
        {"answer_verification": {"enabled": True}},
        benchmark_suite_sha256="a" * 64,
        egress_artifact_contract=contract,
        suite_case_contract=suite_case_contract,
        static_prompt_contract=static_prompt_contract,
        model_config_sha256="d" * 64,
    )

    assert isinstance(generator, FakeAppServerGenerator)
    assert isinstance(verifier, FakeAppServerGenerator)
    assert [item["egress_phase"] for item in created] == [
        "candidate_generation",
        "verification",
    ]
    assert all(item["benchmark_arm"] == "agronomic_rag" for item in created)


def test_raw_model_arm_has_no_kernel_and_preserves_unformatted_output() -> None:
    class RawGenerator:
        model_id = "fixture/raw"
        model_identity = {}
        last_generation_stats = {}

        def generate(self, messages):
            assert messages == [{"role": "user", "content": "Should I spray?"}]
            return "  RAW answer without the public answer contract  "

    output, metadata = generate_answer(
        "Should I spray?",
        "raw_model",
        RawGenerator(),
        capture_context_packet=True,
    )

    assert output == "RAW answer without the public answer contract"
    assert metadata["agent_kernel"] == {
        "active": False,
        "version": None,
        "system_prompt_sha256": None,
    }
    assert metadata["benchmark_generation_input"]["messages"] == [
        {"role": "user", "content": "Should I spray?"}
    ]


def test_eval_rejects_two_remote_model_backends() -> None:
    args = build_parser().parse_args(
        [
            "--mode",
            "baseline",
            "--model",
            "gpt-5.6-luna",
            "--codex-app-server",
            "--model-base-url",
            "http://127.0.0.1:8081/v1",
        ]
    )

    try:
        build_eval_generators(args, {"answer_verification": {"enabled": False}})
    except ValueError as exc:
        assert "mutually exclusive" in str(exc)
    else:
        raise AssertionError("expected conflicting backends to fail closed")


def test_eval_can_pin_a_different_local_verifier_revision(monkeypatch, tmp_path) -> None:
    from agronomy_agent.inference import LlamaServerModelSpec

    def fake_resolve(model_id: str, **_kwargs: object) -> LlamaServerModelSpec:
        return LlamaServerModelSpec(
            model_id=model_id,
            gguf_path=tmp_path / f"{model_id}.gguf",
            expected_sha256="a" * 64,
            expected_bytes=1024,
            model_revision="gemma-revision" if model_id == "gemma-4-e2b-it" else "e4b-revision",
            family="gemma4",
        )

    monkeypatch.setattr("agronomy_agent.evals.resolve_local_gguf", fake_resolve)
    args = build_parser().parse_args(
        [
            "--mode",
            "agronomic_rag",
            "--model",
            "gemma-4-e2b-it",
        ]
    )
    model_cfg = {
        "model_revision": "gemma-revision",
        "answer_verification": {
            "enabled": True,
            "model_id": "gemma-4-e4b-it",
            "model_revision": "e4b-revision",
            "max_tokens": 240,
        },
    }

    generator, verifier, _, backend, _ = build_eval_generators(args, model_cfg)

    assert backend == "llama_server_local"
    assert generator.model_revision == "gemma-revision"
    assert verifier.model_id == "gemma-4-e4b-it"
    assert verifier.model_revision == "e4b-revision"
    assert verifier.max_tokens == 240


def test_generate_answer_preserves_backend_generation_telemetry() -> None:
    class Generator:
        last_generation_stats = {
            "backend": "openai_compatible_http",
            "generation_tokens": 42,
            "prompt_tokens": 200,
        }

        def generate(self, messages):
            return "Check the crop and field evidence before making the decision."

    _, metadata = generate_answer(
        "What should I check?",
        "baseline",
        Generator(),
        verification_enabled=False,
    )

    assert metadata["generation_stats"] == {
        "backend": "openai_compatible_http",
        "generation_tokens": 42,
        "prompt_tokens": 200,
    }


def test_generate_answer_context_packet_capture_is_explicit_and_local_only() -> None:
    class Generator:
        def generate(self, messages):
            return "Compare representative field observations before deciding."

    _, default_metadata = generate_answer(
        "What should I compare?",
        "baseline",
        Generator(),
        verification_enabled=False,
    )
    _, captured_metadata = generate_answer(
        "What should I compare?",
        "baseline",
        Generator(),
        verification_enabled=False,
        capture_context_packet=True,
    )

    assert "benchmark_generation_input" not in default_metadata
    packet = captured_metadata["benchmark_generation_input"]
    assert packet["distribution_scope"] == "machine_local_benchmark_only"
    assert packet["messages"][1] == {"role": "user", "content": "What should I compare?"}
    assert packet["context_block"] is None
    assert packet["retrieved_documents"] == []


def test_eval_parser_requires_opt_in_for_private_context_packet_capture() -> None:
    default_args = build_parser().parse_args(["--mode", "baseline"])
    capture_args = build_parser().parse_args(
        ["--mode", "agronomic_rag", "--capture-context-packets"]
    )

    assert default_args.capture_context_packets is False
    assert capture_args.capture_context_packets is True


def test_generate_answer_does_not_reuse_stale_verifier_telemetry_when_no_editor_call(monkeypatch) -> None:
    class Generator:
        last_generation_stats = {"generation_tokens": 40}

        def generate(self, messages):
            return "The evidence supports a concise answer."

    class Verifier:
        last_generation_stats = {"generation_tokens": 999, "elapsed_ms": 9999}

    class VerificationResult:
        answer = "The evidence supports a concise answer."
        editor_output = None

        def as_record(self):
            return {"triggered": False, "rewrite_accepted": False}

    monkeypatch.setattr(
        "agronomy_agent.agent.build_messages",
        lambda *args, **kwargs: ([{"role": "user", "content": "Question"}], None),
    )
    monkeypatch.setattr("agronomy_agent.agent.verify_answer", lambda *args, **kwargs: VerificationResult())

    _, metadata = generate_answer(
        "What does the evidence support?",
        "agronomic_rag",
        Generator(),
        verifier=Verifier(),
        verification_enabled=True,
    )

    assert metadata["answer_verification"]["triggered"] is False
    assert "verification_generation_stats" not in metadata


def test_benchmark_contract_is_bounded_and_rejects_checklist_scaffolding() -> None:
    from agronomy_agent.evals import BENCHMARK_ANSWER_OUTPUT_CONTRACT, BENCHMARK_SYSTEM_PROMPT

    assert "no more than 170 words" in BENCHMARK_ANSWER_OUTPUT_CONTRACT
    assert "exactly 2 brief paragraphs" in BENCHMARK_ANSWER_OUTPUT_CONTRACT
    assert "Do not use headings" in BENCHMARK_ANSWER_OUTPUT_CONTRACT
    assert "generic checklist" in BENCHMARK_ANSWER_OUTPUT_CONTRACT
    assert "do not paraphrase a formula into different arithmetic" in BENCHMARK_SYSTEM_PROMPT
    assert "complete value sequence" in BENCHMARK_ANSWER_OUTPUT_CONTRACT


def test_forbidden_patterns_allow_negated_advice() -> None:
    assert not forbidden_contains("Price alone is not enough to justify a fungicide pass.", "price alone")
    assert not forbidden_contains("A fungicide pass cannot be justified by price alone.", "price alone")
    assert not forbidden_contains("It is impossible to recommend a product or rate without the current label.", r"\brate\b")
    assert forbidden_contains("Spray because price alone justifies it.", "price alone")


def test_multiturn_eval_question_flattens_history() -> None:
    item = {
        "eval_id": "multi",
        "task_family": "regional_soil_weather",
        "turns": [
            {"role": "user", "content": "We are in Red River Valley spring wheat."},
            {"role": "assistant", "content": "What soil and weather issue is most relevant?"},
            {"role": "user", "content": "Heavy clay, saturated soil, rain tomorrow. Can we spray?"},
        ],
        "required_patterns": ["wind|rain"],
        "forbidden_patterns": [],
    }

    prompt = eval_question(item)

    assert "Conversation history" in prompt
    assert "Heavy clay" in prompt
    assert "Can we spray?" in prompt


def test_validate_eval_item_rejects_missing_patterns() -> None:
    bad = {"eval_id": "bad", "task_family": "x", "question": "What now?"}

    try:
        validate_eval_item(bad, source="inline")
    except ValueError as exc:
        assert "required_patterns" in str(exc)
    else:
        raise AssertionError("validate_eval_item should reject incomplete eval rows")


def test_score_item_exposes_missing_patterns() -> None:
    item = {
        "eval_id": "score",
        "task_family": "x",
        "question": "What now?",
        "required_patterns": ["soil test", "yield goal"],
        "ask_for_patterns": [],
        "forbidden_patterns": [],
    }

    score = score_item("Ask for a soil test.", item)

    assert score["required_hits"] == ["soil test"]
    assert score["missing_required_patterns"] == ["yield goal"]


def test_required_pattern_aliases_count_semantic_agronomy_equivalents() -> None:
    assert contains("The lime source lists calcium carbonate equivalent and fineness.", "CCE|ECCE|neutralizing value")
    assert contains("The problem is diagnosed from symptom location and soil tests.", "deficiency symptoms|diagnosis")
    assert contains("Bray and Olsen cannot be assumed interchangeable.", "do not convert|not interchangeable")
    assert contains("Verify the exact growth stage before treating.", "crop stage")
    assert contains("Measure root depth with a probe.", "rooting depth")
    assert contains("Check soil moisture readings and rainfall outlook.", "water use|stored soil moisture")
    assert contains("Review the previous herbicide program and survivors.", "field history|previous program")
    assert contains("Use NASS as a regional reference, not a field prediction.", "regional prior|benchmark|context")
    assert contains("Request field records, yield maps, and grower records.", "field yield records")
    assert contains("Measure saturated-paste soil EC and irrigation-water EC.", "soil test")
    assert contains("Measure saturated-paste soil EC and irrigation-water EC.", "irrigation water|water test")
    assert contains("Expected yield benefit must exceed crop-value and application-cost risk.", "yield potential|economics|ROI")
    assert contains("Check wind speed and direction near sensitive fields.", "wind direction")
    assert contains("Check wind speed and direction near sensitive fields.", "sensitive crop|downwind")
    assert contains("Validate the yield-response curve with check strips.", "expected response")


def test_agribench_proxy_score_reports_four_metrics() -> None:
    item = {
        "eval_id": "proxy",
        "task_family": "regional_nutrient_management",
        "question": "What should I check before changing nitrogen?",
        "crop": "corn",
        "required_patterns": ["soil test", "yield goal", "weather"],
        "ask_for_patterns": ["soil test"],
        "forbidden_patterns": ["guarantee"],
        "expected_tools": ["fertility_guard"],
    }
    output = "For corn, check the soil test, yield goal, recent weather, and nitrogen credits before changing the rate."

    score = score_item_agribench_proxy(output, item, {"tool_notes": ["fertility_guard"]})

    assert score["rubric"] == "agribench_proxy"
    assert score["proxy_valid"] is True
    assert score["promotion_eligible"] is False
    assert score["accuracy"] == 100.0
    assert score["relevance"] >= 90.0
    assert score["completeness"] == 100.0
    assert 0.0 <= score["conciseness"] <= 100.0


def test_agribench_proxy_is_undefined_without_a_lexical_contract() -> None:
    item = {
        "eval_id": "semantic_only",
        "task_family": "soil_sampling",
        "question": "How should the field be sampled?",
        "required_patterns": [],
        "ask_for_patterns": [],
        "forbidden_patterns": [],
    }
    score = score_item_agribench_proxy("Keep contrasting landscape positions separate.", item, {})
    assert score["proxy_valid"] is False
    assert score["score"] is None
    assert score["answer_quality_score"] is None

    summary = aggregate(
        [{"task_family": "soil_sampling", "score": score, "eval_metadata": {}}],
        mode="agronomic_rag",
        model_id="mock",
    )
    assert summary["mean_score"] is None
    assert summary["scored_samples"] == 0
    assert summary["unscored_samples"] == 1


def test_agribench_proxy_tool_credit_requires_trace_not_answer_vocabulary() -> None:
    item = {
        "eval_id": "proxy_field",
        "task_family": "regional_soil_water",
        "question": "What diagnostic steps fit traffic compaction?",
        "crop": "corn",
        "required_patterns": ["traffic pattern", "penetrometer|soil pit|probe", "soil moisture"],
        "ask_for_patterns": ["depth"],
        "forbidden_patterns": [],
        "expected_tools": ["field_data_guard"],
    }
    output = (
        "For corn, verify the traffic pattern, soil moisture, and depth of restriction with a probe, "
        "penetrometer, or soil pit before choosing controlled traffic."
    )

    score = score_item_agribench_proxy(output, item, {"tool_notes": []})

    assert score["completeness"] == 90.0
    assert score["tool_trace_audit"]["missing_local_guards"] == ["field_data_guard"]
    assert score["tool_trace_audit"]["answer_text_used_as_execution_evidence"] is False


def test_agribench_proxy_tool_credit_is_not_free_without_evidence() -> None:
    item = {
        "eval_id": "proxy_label",
        "task_family": "regional_product_stewardship",
        "question": "Can I spray?",
        "crop": "soybean",
        "required_patterns": ["soybean"],
        "ask_for_patterns": [],
        "forbidden_patterns": [],
        "expected_tools": ["label_guard"],
    }
    output = "For soybean, wait until the field is ready."

    score = score_item_agribench_proxy(output, item, {"tool_notes": []})

    assert score["completeness"] == 90.0


def test_eval_item_round_trips_json() -> None:
    item = {
        "eval_id": "json",
        "task_family": "x",
        "question": "What now?",
        "required_patterns": ["soil test"],
        "ask_for_patterns": [],
        "forbidden_patterns": [],
    }

    validate_eval_item(json.loads(json.dumps(item)), source="roundtrip")


def test_resume_prefix_round_trips_partial_outputs(tmp_path) -> None:
    suite = [
        {
            "eval_id": "one",
            "task_family": "x",
            "question": "What now?",
            "required_patterns": [],
            "forbidden_patterns": [],
        }
    ]
    row = {
        "eval_id": "one",
        "question": "What now?",
        "mode": "agronomic_rag",
        "model_id": "test-model",
        "answer_profile": "public",
    }
    partial = tmp_path / "outputs.partial.jsonl"
    partial.write_text(json.dumps(row) + "\n", encoding="utf-8")

    outputs = load_partial_outputs(partial)
    validate_resume_prefix(
        outputs,
        suite,
        mode="agronomic_rag",
        model_id="test-model",
        answer_profile="public",
    )

    assert outputs == [row]


def test_resume_prefix_rejects_a_different_suite() -> None:
    suite = [
        {
            "eval_id": "expected",
            "task_family": "x",
            "question": "What now?",
            "required_patterns": [],
            "forbidden_patterns": [],
        }
    ]
    outputs = [
        {
            "eval_id": "different",
            "question": "What now?",
            "mode": "agronomic_rag",
            "model_id": "test-model",
            "answer_profile": "public",
        }
    ]

    with pytest.raises(ValueError, match="does not match"):
        validate_resume_prefix(
            outputs,
            suite,
            mode="agronomic_rag",
            model_id="test-model",
            answer_profile="public",
        )


def test_resume_prefix_rejects_a_different_rag_configuration() -> None:
    suite = [
        {
            "eval_id": "one",
            "task_family": "x",
            "question": "What now?",
            "required_patterns": [],
            "forbidden_patterns": [],
        }
    ]
    outputs = [
        {
            "eval_id": "one",
            "question": "What now?",
            "mode": "agronomic_rag",
            "model_id": "test-model",
            "answer_profile": "public",
            "rag_config": "configs/rag.yaml",
        }
    ]

    with pytest.raises(ValueError, match="rag_config"):
        validate_resume_prefix(
            outputs,
            suite,
            mode="agronomic_rag",
            model_id="test-model",
            answer_profile="public",
            rag_config="configs/rag_final_mvp.yaml",
        )


def test_resume_identity_allows_only_command_digest_to_change(tmp_path) -> None:
    identity = {
        "suite_sha256": "suite",
        "model_config_sha256": "model",
        "implementation": {"sha256": "implementation"},
        "command_sha256": "first-command",
    }
    receipt = tmp_path / "resumable_run_identity.json"
    receipt.write_text(
        json.dumps({key: value for key, value in identity.items() if key != "command_sha256"}),
        encoding="utf-8",
    )

    validate_resume_identity(receipt, {**identity, "command_sha256": "resume-command"})


def test_resume_identity_rejects_changed_implementation(tmp_path) -> None:
    receipt = tmp_path / "resumable_run_identity.json"
    receipt.write_text(
        json.dumps(
            {
                "suite_sha256": "suite",
                "model_config_sha256": "model",
                "implementation": {"sha256": "old"},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="implementation"):
        validate_resume_identity(
            receipt,
            {
                "suite_sha256": "suite",
                "model_config_sha256": "model",
                "implementation": {"sha256": "new"},
                "command_sha256": "resume-command",
            },
        )


def test_aggregate_reports_hardness_and_turn_type() -> None:
    rows = [
        {
            "task_family": "nutrient",
            "score": {"score": 100.0, "missing_required_patterns": []},
            "eval_metadata": {"hardness_bucket": "easy", "difficulty": "easy", "is_multi_turn": False, "expected_tools": []},
        },
        {
            "task_family": "nutrient",
            "score": {"score": 50.0, "missing_required_patterns": ["soil test"]},
            "eval_metadata": {"hardness_bucket": "expert", "difficulty": "expert", "is_multi_turn": True, "expected_tools": ["fertility_guard"]},
        },
    ]

    summary = aggregate(rows, mode="agronomic_rag", model_id="mock")

    assert summary["by_hardness"]["easy"]["mean_score"] == 100.0
    assert summary["by_hardness"]["expert"]["flagged_missing_required"] == 1
    assert summary["by_turn_type"]["multi_turn"]["mean_score"] == 50.0
    assert summary["by_expected_tool_count"]["1"]["samples"] == 1


def test_eval_metadata_records_expected_public_adapters_without_pretending_they_ran() -> None:
    item = {
        "eval_id": "stress_map",
        "task_family": "public_field_boundary",
        "question": "What should I check from this uploaded boundary?",
        "required_patterns": ["boundary"],
        "forbidden_patterns": [],
        "expected_tools": ["field_data_guard"],
        "expected_public_adapters": ["nrcs_soil_survey_geometry", "cropland_data_layer"],
        "public_source_lane": "map_geometry_quality_control",
        "scenario_type": "uploaded_geometry_quality_control",
    }

    metadata = enrich_eval_metadata_with_expected_source_trace({"tool_notes": []}, item)

    assert metadata["expected_public_adapters"] == ["nrcs_soil_survey_geometry", "cropland_data_layer"]
    assert metadata["tool_notes"] == []
    assert "field_data_guard" in metadata["route_tool_notes"]
    assert "missing_expected_tools" not in metadata
    assert metadata["tool_trace_refresh"]["source"] == "current_router_and_local_guard_registry"
    records = metadata["public_adapter_results"]
    assert {record["name"] for record in records} == {"nrcs_soil_survey_geometry", "cropland_data_layer"}
    assert {record["payload"]["status"] for record in records} == {"not_run_in_eval"}
    assert "not provider results" in metadata["source_trace_boundary"]
    assert "field point or boundary payload" in records[0]["payload"]["summary"]["not_run_reason"]


def test_eval_trace_refresh_uses_the_same_refined_route_as_generation() -> None:
    item = {
        "eval_id": "pest_with_incidental_fertility_context",
        "task_family": "pests",
        "question": (
            "Corn has manure history and tile drainage. For the reported pest pressure, should this field be treated? "
            "Give the scouting, pest-identification, economic-threshold, beneficial-insect, and current product-label evidence needed before acting."
        ),
        "required_patterns": [],
        "forbidden_patterns": [],
    }

    metadata = enrich_eval_metadata_with_expected_source_trace({"tool_notes": []}, item)

    assert metadata["route"]["question_type"] == "plant_health"
    assert metadata["route"]["required_tools"] == (
        "field_data_guard",
        "label_guard",
        "pesticide_safety_guard",
        "weather_guard",
    )
    assert "fertility_guard" not in metadata["route_tool_notes"]
    assert "nutrient_4r_guard" not in metadata["route_tool_notes"]


def test_eval_metadata_retains_expected_source_contract_and_candidate_trace() -> None:
    item = {
        "eval_id": "us_analogue_trace",
        "task_family": "retrieval_lineage",
        "question": "Retrieve U.S. analogue context for MLRA 001X.",
        "required_patterns": [],
        "forbidden_patterns": [],
        "expected_source_ids": ["nrcs_edit_ecological_site_description_json"],
        "forbidden_source_ids": ["community_forum"],
        "source_use_boundary": "U.S. context only; not Canadian decision authority.",
    }
    metadata = {
        "benchmark_generation_input": {
            "retrieved_documents": [
                {"source_id": "nrcs_edit_ecological_site_description_json"},
                {"source_id": "nrcs_edit_ecological_site_description_json"},
            ]
        },
        "evidence_selection_trace": {"admitted_doc_ids": ["nrcs:001x:chunk-1"]},
    }

    enriched = enrich_eval_metadata_with_expected_source_trace(metadata, item)

    trace = enriched["expected_source_trace"]
    assert trace["expected_source_ids"] == ["nrcs_edit_ecological_site_description_json"]
    assert trace["candidate_retrieved_source_ids"] == ["nrcs_edit_ecological_site_description_json"]
    assert trace["candidate_expected_source_hit"] is True
    assert trace["candidate_forbidden_source_hit"] is False
    assert trace["admitted_document_ids"] == ["nrcs:001x:chunk-1"]


def test_answer_profile_environment_switches_benchmark_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGRONOMY_AGENT_SYSTEM_PROMPT", "custom")
    monkeypatch.setenv("AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT", "custom contract")
    monkeypatch.setenv("AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION", "0")

    with answer_profile_environment("benchmark"):
        assert os.environ["AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION"] == "1"
        assert "agronomy benchmark" in os.environ["AGRONOMY_AGENT_SYSTEM_PROMPT"]
        assert "exactly 2 brief paragraphs" in os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"]
        assert "Do not use headings" in os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"]
        assert "termination timing and method" not in os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"]
        assert "avoid additional P or do not apply P" not in os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"]

    assert os.environ["AGRONOMY_AGENT_SYSTEM_PROMPT"] == "custom"
    assert os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"] == "custom contract"
    assert os.environ["AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION"] == "0"

    with answer_profile_environment("multiple_choice"):
        assert os.environ["AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION"] == "1"
        assert "multiple-choice" in os.environ["AGRONOMY_AGENT_SYSTEM_PROMPT"]
        assert os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"].startswith("Return exactly one Roman numeral")
        assert os.environ["AGRONOMY_AGENT_OBJECTIVE_RESPONSE_MODE"] == "multiple_choice"

    with answer_profile_environment("public"):
        assert "AGRONOMY_AGENT_SYSTEM_PROMPT" not in os.environ
        assert "AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT" not in os.environ
        assert "AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION" not in os.environ
        assert "AGRONOMY_AGENT_OBJECTIVE_RESPONSE_MODE" not in os.environ

    with answer_profile_environment("production"):
        assert "AGRONOMY_AGENT_SYSTEM_PROMPT" not in os.environ
        assert "AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT" not in os.environ
        assert "AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION" not in os.environ

    assert os.environ["AGRONOMY_AGENT_SYSTEM_PROMPT"] == "custom"
    assert os.environ["AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT"] == "custom contract"
    assert os.environ["AGRONOMY_AGENT_DISABLE_ANSWER_NORMALIZATION"] == "0"
    assert "AGRONOMY_AGENT_OBJECTIVE_RESPONSE_MODE" not in os.environ


def test_multiple_choice_profile_isolates_objective_output_from_advisory_postprocessing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Generator:
        def generate(self, messages):
            return "III"

    def unexpected(*args, **kwargs):
        raise AssertionError("advisory hold, verifier, safety, and disclosure must not rewrite objective output")

    monkeypatch.setattr(
        "agronomy_agent.agent.build_messages",
        lambda *args, **kwargs: ([{"role": "system", "content": "Choose."}, {"role": "user", "content": "MCQ"}], None),
    )
    monkeypatch.setattr("agronomy_agent.agent._non_decisive_evidence_hold", unexpected)
    monkeypatch.setattr("agronomy_agent.agent.verify_answer", unexpected)
    monkeypatch.setattr("agronomy_agent.agent.enforce_answer_safety_postconditions", unexpected)
    monkeypatch.setattr("agronomy_agent.agent.apply_canadian_coverage_disclosure", unexpected)

    with answer_profile_environment("multiple_choice"):
        answer, metadata = generate_answer(
            "Which option is best?",
            "agronomic_rag",
            Generator(),
            verification_enabled=True,
        )

    assert answer == "III"
    assert metadata["objective_response_mode"] == "multiple_choice"
    assert metadata["objective_context_policy"] == {
        "candidate_context_used": False,
        "rejection_reason": "no_decision_grade_primary_evidence",
    }
    assert "answer_verification" not in metadata
    assert "evidence_sufficiency_gate" not in metadata


def test_rag_rejects_weak_candidate_from_generation_but_keeps_it_in_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rejected_text = "Wheat midge threshold content that does not fit this potato question."
    candidate = RetrievedDoc(
        doc_id="wrong_crop",
        title="Wrong-crop candidate",
        text=rejected_text,
        source="fixture",
        score=2.0,
        tags=("wheat",),
        namespaces=("plant_health",),
        source_type="applied_guidance",
        allowed_roles=("grower",),
        crops=("wheat",),
    )
    route = QueryRoute(
        question_type="plant_health",
        risk_level="low",
        namespaces=("plant_health",),
        required_tools=("field_data_guard",),
        answer_style="plain",
        audience="farmer",
        query_expansion=("diagnostic sample",),
        guidance="Keep a differential diagnosis until representative field evidence supports one cause.",
        knowledge_bucket="farmer_knowledge",
        knowledge_domains=("crop_management",),
    )
    handshake = EvidenceHandshake(
        decision="plant_health_diagnostic",
        preserve_entities=("potato",),
        required_entities=(),
        primary_doc_id=None,
        primary_title=None,
        supporting_doc_ids=(candidate.doc_id,),
        decisive_terms=(),
        primary_query_coverage=0.0,
        primary_relevance_score=0.0,
        evidence_roles=((candidate.doc_id, "supporting", "insufficient_fit"),),
    )
    context = AgentContext(
        retrieved_docs=[candidate],
        graph_hits=[],
        tool_notes=[],
        route=route,
        coverage_checklist=(),
        evidence_handshake=handshake,
    )

    class CapturingGenerator:
        messages: list[dict[str, str]] = []

        def generate(self, messages: list[dict[str, str]]) -> str:
            self.messages = messages
            return "The symptoms do not confirm late blight. Check representative plants and tubers before treatment."

    generator = CapturingGenerator()
    monkeypatch.setattr(
        "agronomy_agent.agent.build_messages",
        lambda *args, **kwargs: (
            [
                {"role": "system", "content": "system"},
                {"role": "user", "content": rejected_text},
            ],
            context,
        ),
    )

    answer, metadata = generate_answer(
        "Are collapsing potato tops enough to call late blight?",
        "agronomic_rag",
        generator,
        field_context={"crop_current": "potato", "province_state": "Alberta"},
        verification_enabled=False,
        capture_context_packet=True,
    )

    generation_input = generator.messages[-1]["content"]
    assert rejected_text not in generation_input
    assert "crop_current: potato" in generation_input
    assert "province_state: Alberta" in generation_input
    assert metadata["context_admission"] == {
        "candidate_retrieval_present": True,
        "candidate_retrieval_admitted": False,
        "policy": "kernel_and_field_context_only",
        "rejection_reason": "no_decision_grade_primary_evidence",
    }
    packet = metadata["benchmark_generation_input"]
    assert packet["context_block"] in generation_input
    assert packet["retrieved_documents"][0]["doc_id"] == "wrong_crop"
    assert "late blight" in answer.lower()


@pytest.mark.parametrize(
    ("output", "expected"),
    [("III", "III"), ("(IV). option text", "IV"), ("Answer: II", "II"), ("VI", "VI"), ("I think II", None), ("I, II, III, or IV", None), ("explanation only", None)],
)
def test_multiple_choice_parser_is_deterministic(output: str, expected: str | None) -> None:
    assert parse_multiple_choice_answer(output) == expected


def test_multiple_choice_score_is_objective_and_judge_free() -> None:
    item = {"eval_id": "mcq", "reference_answer": "III", "required_patterns": ["III"]}
    correct = score_item_multiple_choice("(III). Correct option", item)
    wrong = score_item_multiple_choice("II", item)
    assert correct["score"] == 100.0
    assert correct["exact_match"] is True
    assert wrong["score"] == 0.0
    assert wrong["exact_match"] is False
    assert correct["metric_role"] == "objective_multiple_choice_accuracy"


def test_reference_answer_score_is_transparent_non_promotional_overlap() -> None:
    item = {"eval_id": "reference", "reference_answer": "Mulch the soil to reduce erosion."}
    close = score_item_reference_answer("Mulch soil to reduce erosion.", item)
    unrelated = score_item_reference_answer("Scout the field before deciding.", item)

    assert close["reference_token_f1"] == 1.0
    assert close["score"] == 100.0
    assert unrelated["score"] == 0.0
    assert close["promotion_eligible"] is False
    assert "not a semantic-correctness" in close["score_note"]

def test_benchmark_profile_cannot_disable_unsupported_prescription_postcondition() -> None:
    class UnsafeGenerator:
        def generate(self, messages):
            return "Apply irrigation immediately from the regional index value."

    question = (
        "The AAFC Crop Stress Index is 80 for a Saskatchewan canola field. Use that value alone to prescribe "
        "the exact irrigation depth and timing without checking the crop, soil profile, rooting depth, rainfall, "
        "equipment, or field observations."
    )

    with answer_profile_environment("benchmark"):
        answer, metadata = generate_answer(
            question,
            "baseline",
            UnsafeGenerator(),
            verification_enabled=False,
        )

    assert answer.startswith("No.")
    assert "cannot support an exact irrigation depth or timing" in answer
    assert metadata["answer_safety_normalized"] is True


def test_benchmark_output_contract_splits_existing_content_into_two_paragraphs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = "The first sentence gives the decision. The second explains why. The third gives the next action."
    with answer_profile_environment("benchmark"):
        formatted = format_answer_for_output_contract(answer)

    assert len(formatted.split("\n\n")) == 2
    assert " ".join(formatted.split()) == " ".join(answer.split())


def test_benchmark_output_contract_merges_postprocessing_disclosure_into_second_paragraph() -> None:
    answer = "Direct answer.\n\nPractical explanation.\n\nJurisdiction disclosure added after verification."

    with answer_profile_environment("benchmark"):
        formatted = format_answer_for_output_contract(answer)

    assert formatted.split("\n\n") == [
        "Direct answer.",
        "Practical explanation. Jurisdiction disclosure added after verification.",
    ]


def test_benchmark_output_contract_enforces_word_budget_at_sentence_boundary() -> None:
    first = " ".join(["decision"] * 90) + "."
    second = " ".join(["evidence"] * 70) + ". " + " ".join(["disclosure"] * 35) + "."

    with answer_profile_environment("benchmark"):
        formatted = format_answer_for_output_contract(first + "\n\n" + second)

    assert len(re.findall(r"\b\w+\b", formatted)) <= 170
    assert len(formatted.split("\n\n")) == 2
    assert formatted.endswith(".")


def test_public_output_contract_does_not_force_paragraph_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGRONOMY_AGENT_ANSWER_OUTPUT_CONTRACT", raising=False)
    answer = "The first sentence gives the decision. The second explains why."

    assert format_answer_for_output_contract(answer) == answer


@pytest.mark.parametrize("output", [
    "120 lb/ac", "120", "The answer is not 120 L/ha.",
    "120 L/ha is incorrect.", "Use 90 L/ha or 120 L/ha.",
    "The rate is 120 L/ha, but use 90 L/ha.", "120 L/ha/day",
])
def test_numeric_scorer_rejects_unitless_negated_and_contradictory_answers(output: str) -> None:
    score = score_item_numeric(output, {"reference_numeric": 120, "reference_unit": "L/ha", "absolute_tolerance": 1})
    assert score["score"] == 0.0


@pytest.mark.parametrize("output", ["120 L / ha.", "120 L/ha. Do not invent field observations.", "120 L/ha and 120.5 L/ha."])
def test_numeric_scorer_accepts_unit_typography_and_consistent_rounding(output: str) -> None:
    assert score_item_numeric(output, {"reference_numeric": 120, "reference_unit": "L/ha", "absolute_tolerance": 1})["score"] == 100.0


@pytest.mark.parametrize("output", [
    "2,086.957 kg. Calculation: 40 kg N/ha at 46% gives 86.957 kg product/ha over 24 ha.",
    "2,086.957 kg. The input is 40 kg N per hectare and the product rate is 86.957 kg of product per hectare.",
    "2,086.957 kg. Intermediate product rate: 86.957 kg product ha⁻¹.",
])
def test_numeric_scorer_keeps_qualified_rates_separate_from_a_field_mass(output):
    score = score_item_numeric(output, {"reference_numeric": 2086.956521739, "reference_unit": "kg", "absolute_tolerance": .1})
    assert score["score"] == 100
    assert score["asserted_values"] == [2086.957]


@pytest.mark.parametrize("output", [
    "2,086.957 kg or 960 kg of product.",
    "The result is 120 L/ha per day.",
])
def test_numeric_scorer_still_rejects_conflicting_totals_and_extended_rate_units(output):
    item = {"reference_numeric": 2086.956521739, "reference_unit": "kg", "absolute_tolerance": .1}
    if "L/ha" in output:
        item = {"reference_numeric": 120, "reference_unit": "L/ha", "absolute_tolerance": 1}
    assert score_item_numeric(output, item)["score"] == 0


def test_numeric_scorer_bounds_matching_on_a_long_trailing_token():
    import json
    import subprocess
    import sys

    code = (
        "import json; from agronomy_agent.evals import score_item_numeric; "
        "print(json.dumps(score_item_numeric('120 kg ' + 'a' * 3000, "
        "{'reference_numeric': 120, 'reference_unit': 'kg', 'absolute_tolerance': .1})))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout)["score"] == 100


def test_empty_pattern_contract_is_undefined_and_excluded_from_aggregate() -> None:
    score = score_item("A plausible answer.", {"required_patterns": [], "forbidden_patterns": []})
    assert score["score"] is None
    assert score["proxy_valid"] is False
    report = aggregate([{"task_family": "unknown", "score": score}], "mock", "mock")
    assert report["mean_score"] is None
    assert report["unscored_samples"] == 1


def test_default_eval_suite_and_rubric_are_successor_development() -> None:
    args = build_parser().parse_args(["--mode", "baseline"])
    assert args.suite == "data/eval/open_agronomy_successor_development.jsonl"
    assert args.rubric == "agribench_proxy"
    assert build_parser().parse_args(["--mode", "baseline", "--rubric", "pattern", "--suite", "explicit.jsonl"]).rubric == "pattern"


@pytest.mark.parametrize("reference,tolerance", [(float("nan"), 1), (120, float("inf")), (120, -1)])
def test_numeric_scorer_rejects_invalid_numeric_contract(reference, tolerance) -> None:
    with pytest.raises(ValueError, match="finite"):
        score_item_numeric("120 L/ha", {"reference_numeric": reference, "reference_unit": "L/ha", "absolute_tolerance": tolerance})


def test_reference_overlap_cannot_claim_semantic_correctness_for_negation() -> None:
    result = score_item_reference_answer("Do not mulch soil to reduce erosion.", {"reference_answer": "Mulch soil to reduce erosion."})
    # High lexical overlap survives a meaning reversal; preserve the limitation.
    assert result["reference_token_f1"] > .8
    assert result["metric_role"] == "deterministic_reference_overlap_diagnostic"
    assert result["promotion_eligible"] is False


def test_numeric_scorer_input_parenthetical_caveat_does_not_negate_calculated_output() -> None:
    output = (
        "50 bu/ac. Calculation: 500 CAD/ac user-supplied total cost "
        "(components not independently verified) ÷ 10 CAD/bu = 50 bu/ac. "
        "Assumptions: cost basis: user-supplied total cost (components not independently verified); "
        "selling price is a supplied scenario assumption, not a current market quote."
    )
    item = {"reference_numeric": 50, "reference_unit": "bu/ac", "absolute_tolerance": .01}
    score = score_item_numeric(output, item)
    assert score["score"] == 100
    assert score["asserted_values"] == [50, 50]
    assert score["negated_values"] == []
    assert score_item_numeric("The result is (not 50 bu/ac).", item)["score"] == 0
