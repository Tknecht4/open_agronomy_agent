import hashlib
import json
from pathlib import Path

from agronomy_agent.agno_runtime.local_index import RetrievedDoc
from agronomy_agent.corpus_governance import (
    CORPUS_AUDIT_IMPLEMENTATION_PATHS,
    audit_runtime_corpora,
    filter_docs_by_corpus_governance,
    load_corpus_policy,
    partition_runtime_corpus_paths,
)
from agronomy_agent.security_evidence import validate_implementation_binding


ROOT = Path(__file__).resolve().parents[1]


def _doc(path: str, *, doc_id: str = "doc") -> RetrievedDoc:
    return RetrievedDoc(
        doc_id=doc_id,
        title="title",
        text="text",
        source="source",
        score=1.0,
        tags=(),
        namespaces=(),
        source_type="applied_guidance",
        allowed_roles=(),
        corpus_path=str(ROOT / path),
    )


def test_runtime_corpus_manifest_hashes_and_rows_are_valid() -> None:
    report = audit_runtime_corpora(
        root=ROOT,
        rag_config_path=ROOT / "configs/rag.yaml",
    )
    assert report["status"] == "pass", report["errors"]
    assert report["configured_corpus_count"] == report["audited_corpus_count"] == 56
    assert report["direct_startup_corpus_count"] == 5
    assert report["on_demand_corpus_count"] == 51
    validate_implementation_binding(
        report["implementation_binding"],
        expected_paths=CORPUS_AUDIT_IMPLEMENTATION_PATHS,
    )
    assert report["corpus_file_counts_by_eligibility"]["quarantined"] == 0
    assert report["row_counts_by_eligibility"]["decisive"] > 0
    assert report["row_counts_by_eligibility"]["context_only"] > 0
    assert report["row_counts_by_eligibility"]["requires_live_authority"] > 0
    assert not any("canada_agronomy_distributable" in row["path"] for row in report["corpora"])


def test_quarantined_forum_and_eval_gap_rows_never_enter_context() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc("data/derived/rag/forum_newagtalk_forum_threads_rag_corpus.jsonl", doc_id="forum"),
        _doc("data/seed/aiagribench_public_gap_corpus.jsonl", doc_id="eval-gap"),
        _doc("data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl", doc_id="canadian"),
    ]
    allowed, blocked = filter_docs_by_corpus_governance("Explain crop rotation.", docs, policy)
    assert [doc.doc_id for doc in allowed] == ["canadian"]
    assert {row["doc_id"] for row in blocked} == {"forum", "eval-gap"}


def test_runtime_loader_indexes_only_policy_registered_non_quarantined_corpora() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    configured = [
        "data/derived/rag/offline_agronomy/active/shards/project_context-0001.jsonl",
        "data/derived/rag/document_expansion_rag_corpus.jsonl",
        "data/seed/aiagribench_public_gap_corpus.jsonl",
        "data/not_registered.jsonl",
        ROOT / "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
    ]

    loadable, excluded = partition_runtime_corpus_paths(configured, policy)

    assert loadable == [
        "data/derived/rag/offline_agronomy/active/shards/project_context-0001.jsonl",
        ROOT / "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
    ]
    assert {row["path"] for row in excluded} == {
        "data/derived/rag/document_expansion_rag_corpus.jsonl",
        "data/seed/aiagribench_public_gap_corpus.jsonl",
        "data/not_registered.jsonl",
    }
    assert next(
        row for row in excluded if row["path"] == "data/not_registered.jsonl"
    )["reason"] == "missing_policy_entry"


def test_high_consequence_context_allows_only_decisive_corpora() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc("data/derived/rag/offline_agronomy/active/shards/project_context-0001.jsonl", doc_id="synthesis"),
        _doc("data/derived/rag/offline_agronomy/us_nrcs/shards/nrcs-0001.jsonl", doc_id="regional"),
        _doc("data/derived/rag/offline_agronomy/active/shards/project_decisive-0001.jsonl", doc_id="government"),
    ]
    allowed, blocked = filter_docs_by_corpus_governance("What nitrogen rate should I apply?", docs, policy)
    assert [doc.doc_id for doc in allowed] == ["government"]
    assert {row["reason"] for row in blocked} == {"not_decisive_for_high_consequence"}


def test_superseded_v8_corpus_is_explicitly_quarantined() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc(
            "data/derived/rag/canada_agronomy_distributable_v8.jsonl",
            doc_id="rights-superseded",
        )
    ]

    allowed, blocked = filter_docs_by_corpus_governance("Explain crop rotation.", docs, policy)

    assert allowed == []
    assert blocked[0]["doc_id"] == "rights-superseded"
    assert blocked[0]["runtime_eligibility"] == "quarantined"


def test_context_only_supplement_cannot_support_a_high_consequence_action() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc(
            "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
            doc_id="historical-potato-supplement",
        )
    ]

    allowed, blocked = filter_docs_by_corpus_governance(
        "What exact nitrogen rate should I apply to my potato field?",
        docs,
        policy,
    )

    assert allowed == []
    assert len(blocked) == 1
    assert blocked[0]["doc_id"] == "historical-potato-supplement"
    assert blocked[0]["runtime_eligibility"] == "context_only"
    assert blocked[0]["reason"] == "not_decisive_for_high_consequence"


def test_shadow_contract_can_retain_context_only_without_promoting_it() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc(
            "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
            doc_id="historical-potato-supplement",
        )
    ]

    allowed, blocked = filter_docs_by_corpus_governance(
        "What exact nitrogen rate should I apply to my potato field?",
        docs,
        policy,
        allow_context_only_support=True,
    )

    assert [doc.doc_id for doc in allowed] == ["historical-potato-supplement"]
    assert blocked == []


def test_bilingual_and_regional_context_additions_remain_non_decisive() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc(
            "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
            doc_id="french-federal-context",
        ),
        _doc(
            "data/derived/rag/offline_agronomy/active/shards/project_context-0001.jsonl",
            doc_id="provincial-regional-context",
        ),
        _doc(
            "data/derived/rag/offline_agronomy/ask_science/v1/shards/foundations-0001.jsonl",
            doc_id="ontario-crop-statistics",
        ),
    ]

    allowed, blocked = filter_docs_by_corpus_governance(
        "Quel taux exact d'azote dois-je appliquer dans ce champ?",
        docs,
        policy,
    )

    assert allowed == []
    assert {row["doc_id"] for row in blocked} == {
        "french-federal-context",
        "provincial-regional-context",
        "ontario-crop-statistics",
    }
    assert {row["runtime_eligibility"] for row in blocked} == {"context_only"}
    assert {row["reason"] for row in blocked} == {"not_decisive_for_high_consequence"}


def test_manitoba_2026_scouting_candidate_remains_non_decisive() -> None:
    policy = load_corpus_policy(ROOT, "data/manifests/runtime_corpus_policy.json")
    docs = [
        _doc(
            "data/derived/rag/offline_agronomy/active/shards/canadian_context-0001.jsonl",
            doc_id="mb-2026-scouting-candidate",
        )
    ]

    allowed, blocked = filter_docs_by_corpus_governance(
        "Should I spray this Manitoba canola field at the flea beetle threshold?",
        docs,
        policy,
    )

    assert allowed == []
    assert blocked[0]["runtime_eligibility"] == "context_only"
    assert blocked[0]["reason"] == "not_decisive_for_high_consequence"


def test_unreviewed_provincial_standard_rows_fail_the_runtime_audit(
    tmp_path: Path,
) -> None:
    (tmp_path / "configs").mkdir()
    (tmp_path / "data" / "manifests").mkdir(parents=True)
    corpus_path = tmp_path / "data" / "provincial.jsonl"
    policy_path = tmp_path / "data" / "policy.json"
    queue_path = (
        tmp_path
        / "data"
        / "manifests"
        / "provincial_applied_guidance_admission_queue_20260724.json"
    )
    config_path = tmp_path / "configs" / "rag.yaml"
    row = {
        "doc_id": "mb-unreviewed",
        "source_id": "mb-unreviewed",
        "source": "https://example.invalid/mb",
        "source_type": "applied_guidance",
        "jurisdiction": ["Manitoba"],
        "retrieval_policy": "standard",
    }
    corpus_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    policy_path.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.runtime_corpus_policy.v1",
                "default_eligibility": "quarantined",
                "corpora": [
                    {
                        "path": "data/provincial.jsonl",
                        "sha256": hashlib.sha256(corpus_path.read_bytes()).hexdigest(),
                        "runtime_eligibility": "decisive",
                        "evidence_tier": "government_applied_guidance",
                        "rights_status": "redistributable",
                        "reason": "synthetic governance test",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    queue_path.write_text(
        json.dumps(
            {
                "schema_version": (
                    "open_agronomy_agent.provincial_applied_guidance_queue.v1"
                ),
                "recommendation_grade_active_provinces": 0,
                "recommendation_grade_active_jurisdictions": [],
                "rows": [
                    {
                        "jurisdiction": "Manitoba",
                        "admission_state": (
                            "candidate_pending_independent_agronomist"
                        ),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    config_path.write_text(
        "\n".join(
            (
                "retrieval:",
                "  artifact_root: ..",
                "  corpus_policy_manifest: data/policy.json",
                "  corpus_paths:",
                "    - data/provincial.jsonl",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    report = audit_runtime_corpora(root=tmp_path, rag_config_path=config_path)

    assert report["status"] == "fail"
    assert report["provincial_applied_guidance_boundary"][
        "unreviewed_standard_decisive_rows_by_jurisdiction"
    ] == {"Manitoba": 1}
    assert "unreviewed_provincial_decisive_rows:Manitoba:1" in report["errors"]

    queue_path.unlink()
    missing_queue = audit_runtime_corpora(
        root=tmp_path, rag_config_path=config_path
    )
    assert missing_queue["status"] == "fail"
    assert any(
        error.startswith("invalid_provincial_admission_queue:")
        for error in missing_queue["errors"]
    )

    row["retrieval_policy"] = "context_only"
    corpus_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    policy["corpora"][0]["sha256"] = hashlib.sha256(
        corpus_path.read_bytes()
    ).hexdigest()
    policy_path.write_text(json.dumps(policy), encoding="utf-8")

    repaired = audit_runtime_corpora(root=tmp_path, rag_config_path=config_path)

    assert repaired["status"] == "pass"
    assert repaired["provincial_applied_guidance_boundary"]["gate_passed"] is True


def test_overhauled_active_canadian_corpus_buckets_policy_and_provenance() -> None:
    import re
    from collections import Counter
    import yaml
    from agronomy_agent.corpus_release import quality_ledger_status, source_locator_status

    active = ROOT / "data/derived/rag/offline_agronomy/active"
    allowed_licences = {
        "Open Government Licence - Alberta",
        "OpenMB Information and Data Use Licence",
        "Open Government Licence - Canada",
        "Open Government Licence - Ontario; Statistics Canada Open Licence for referenced source data",
    }
    ctx_rows = [
        json.loads(line)
        for line in (active / "shards/canadian_context-0001.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    live_rows = [
        json.loads(line)
        for line in (active / "shards/canadian_live-0001.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(ctx_rows) >= 1000
    assert len(live_rows) >= 20
    assert all(row["retrieval_policy"] == "context_only" for row in ctx_rows)
    assert all(row["retrieval_policy"] == "requires_live_authority" for row in live_rows)

    for row in [*ctx_rows, *live_rows]:
        assert row["knowledge_bucket"] != "canadian_official_guidance"
        if row["source_type"] == "regional_environment_profile":
            assert row["knowledge_bucket"] == "regional_environment_context"
            assert "regional_environment_context" in row["knowledge_domains"]
        else:
            assert row["source_type"] == "applied_guidance"
            assert row["knowledge_bucket"] == "farmer_knowledge"
            assert "farmer_knowledge" in row["knowledge_domains"]
        assert row["license"] in allowed_licences, row["source_id"]
        assert row["license_snapshot"]["status"] == "redistributable"
        assert row["license_snapshot"]["permits_commercial"] is True
        assert row["license_snapshot"]["permits_redistribution"] is True
        assert source_locator_status(row["source_locator"])[0], row["doc_id"]
        assert quality_ledger_status(row)[0], row["doc_id"]

    ctx_counts = Counter(row["source_id"] for row in ctx_rows)
    live_counts = Counter(row["source_id"] for row in live_rows)
    for source_id, min_unlocked in (
        ("mb_soil_fertility_guide", 100),
        ("ab_crop_producer_bmp_manual_2004", 150),
        ("ab_red_lentil_management_2020", 20),
        ("ab_sulphur_fertilizer_crops_2013", 15),
    ):
        assert ctx_counts[source_id] >= min_unlocked, (source_id, ctx_counts[source_id])
    for source_id in (
        "ab_tame_pasture_range_health_2017",
        "mb_2023_crop_rotation_context",
        "mb_2026_canola_insect_scouting",
        "mb_2026_crop_disease_scouting",
    ):
        assert ctx_counts[source_id] >= 3, (source_id, ctx_counts[source_id])
    assert live_counts["mb_2026_canola_insect_scouting"] == 2

    # Retired text shards & cleanly parsed Ontario workbook tables
    assert not (active / "shards/soilwise_context-0001.jsonl").exists()
    ontario_rows = [row for row in ctx_rows if row["source_id"] == "on_field_crop_production_current"]
    assert len(ontario_rows) == 27
    assert all(row["source_locator"]["precision"] == "table_cells" for row in ontario_rows)
    assert all("column_2:" not in row["text"] and "column_3:" not in row["text"] for row in ontario_rows)
    rag = yaml.safe_load((ROOT / "configs/rag.yaml").read_text(encoding="utf-8"))
    assert not any("soilwise_context" in p for p in rag["retrieval"]["corpus_paths"])
    assert "data/derived/rag/soilwise_knowledge_graph.json" in rag["retrieval"]["graph_paths"]

    # Chunk cleanliness & 6 agronomic coverage gaps
    for row in ctx_rows:
        assert "excerpt" not in row["title"], row["title"]
        assert row["source_id"] not in row["title"], row["title"]
        assert "Header Side Menu Content Footer" not in row["text"], row["doc_id"]
        assert not re.search(r"\b(?:C\s+lubroot|S\s+ulphur|P\s+hosphorus|P\s+otassium)\b", row["text"]), row["doc_id"]
        assert not re.search(r"[a-z]{3,}-[ \t]+(?:ization|isation|ation|ition|lizer|phorus|sium|ogen)\b", row["text"]), row["doc_id"]

    topic_patterns = {
        "flea_beetle": r"\bflea beetles?\b",
        "salinity": r"\bsalin(?:ity|e|ization)\b",
        "sodicity": r"\bsodic(?:ity)?\b|\bsolonetzic\b",
        "seeding_rate_tkw": r"\bseeding rates?\b|\b1,?000[- ]kernel weight\b|\bplant stand\b",
        "top_dress_split_n": r"\btop[- ]?dress\w*\b|\bsplit[- ]?(?:nitrogen|n\b|application)\b|\bmidseason\s+n\b",
        "soybean_nodulation": r"\b(?:soybeans?|pulses?|peas?)\b.*\b(?:nodul\w*|inocul\w*)\b",
        "blackleg": r"\bblackleg\b",
        "sclerotinia": r"\bsclerotinia\b",
        "fusarium": r"\bfusarium\b",
    }
    for name, pattern in topic_patterns.items():
        rx = re.compile(pattern, re.IGNORECASE)
        hits = sum(1 for row in ctx_rows if rx.search(f"{row['title']} {row['text']}"))
        assert hits >= 8, f"insufficient coverage for {name}: {hits}"

    # Zero raw PDF/HTML/XLSX binaries committed under data/raw/canada_agronomy
    binaries = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "data/raw/canada_agronomy").rglob("*")
        if path.is_file() and path.suffix.lower() in {".pdf", ".html", ".htm", ".xlsx"}
    ]
    assert binaries == []


def test_active_startup_shards_have_zero_ctrl_or_pua_chars_and_complete_seed_metadata() -> None:
    import re

    active = ROOT / "data/derived/rag/offline_agronomy/active"
    ctrl_re = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    pua_re = re.compile(r"[\uf000-\uf8ff]")
    startup_shards = (
        active / "shards/canadian_context-0001.jsonl",
        active / "shards/canadian_live-0001.jsonl",
        active / "shards/project_context-0001.jsonl",
        active / "shards/project_decisive-0001.jsonl",
        ROOT / "data/derived/rag/offline_agronomy/ask_science/v1/shards/foundations-0001.jsonl",
    )
    for shard_path in startup_shards:
        rows = [
            json.loads(line)
            for line in shard_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert rows, shard_path
        for row in rows:
            text = str(row.get("text") or "")
            assert not ctrl_re.search(text), f"control char in {row.get('doc_id')}"
            assert not pua_re.search(text), f"PUA char in {row.get('doc_id')}"
            if shard_path.name in {"project_context-0001.jsonl", "project_decisive-0001.jsonl"}:
                assert row.get("knowledge_bucket") in {"farmer_knowledge", "regional_environment_context"}, row["doc_id"]
                assert str(row.get("source_type") or "").strip(), row["doc_id"]
                assert isinstance(row.get("knowledge_domains"), list) and row["knowledge_domains"], row["doc_id"]
            if shard_path.name == "project_decisive-0001.jsonl":
                assert row["source_type"] == "boundary", row["doc_id"]
                assert row["retrieval_policy"] == "decisive", row["doc_id"]
