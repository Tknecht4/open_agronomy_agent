from __future__ import annotations

import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agronomy_agent.agno_runtime.knowledge_factory import AgnoKnowledgeConfig, LocalAgnoKnowledge, build_knowledge
from agronomy_agent.agno_runtime.local_index import (
    INDEX_CACHE_VERSION,
    LexicalRetriever,
    STOPWORDS,
    agro_tokenize,
    extract_bigrams,
    load_jsonl,
    stem_token,
    tokenize_stemmed,
)
from agronomy_agent.agno_runtime.retriever_adapter import route_to_knowledge_filters
from agronomy_agent.router import classify_query


ROOT = Path(__file__).resolve().parents[1]


def test_agro_tokenize_preserves_short_agronomy_and_unit_tokens() -> None:
    text = (
        "Check soil pH, EC (dS/m), N, P, K, S, Zn, Cu, Mn, Fe, Cl, Ca, Mg, "
        "NO3, NH4, SO4, OM%, lb/ac, kg/ha, bu, ppm, SAR, ESP, CEC, TKW, FHB, IDC, VRA, PHI, REI, PMRA."
    )
    tokens = set(agro_tokenize(text))
    expected = {
        "soil",
        "ph",
        "ec",
        "ds_m",
        "n",
        "p",
        "k",
        "s",
        "zn",
        "cu",
        "mn",
        "fe",
        "cl",
        "ca",
        "mg",
        "no3",
        "nh4",
        "so4",
        "om",
        "om_pct",
        "lb",
        "ac",
        "lb_ac",
        "kg",
        "ha",
        "kg_ha",
        "bu",
        "ppm",
        "sar",
        "esp",
        "cec",
        "tkw",
        "fhb",
        "idc",
        "vra",
        "phi",
        "rei",
        "pmra",
    }
    assert expected <= tokens


def test_agro_tokenize_splits_hyphens_and_underscores_and_cleans_stopwords() -> None:
    tokens = agro_tokenize("Top-dress nitrogen on a heavy clay field with salinity_sodicity risks")
    assert {"top", "dress", "top_dress", "nitrogen", "heavy", "clay", "field", "salinity", "sodicity"} <= set(tokens)
    assert "heavy" not in STOPWORDS
    assert "field" not in STOPWORDS

    filler = agro_tokenize("What are some more very good ways my crops can be doing when they were stressed?")
    for word in ("what", "are", "some", "more", "very", "my", "can", "be", "when", "they", "were"):
        assert word not in filler

    # Possessives and French elisions do not inject spurious 's' or 'n' tokens.
    possessive = agro_tokenize("The farmer's canola crop and l'indice d'azote")
    assert "s" not in possessive
    assert "n" not in possessive
    assert "farmer" in possessive
    assert "indice" in possessive
    assert "azote" in possessive


def test_deterministic_stemmer_normalizes_spelling_and_agronomy_morphology() -> None:
    # UK/US spellings
    assert stem_token("sulphur") == stem_token("sulfur")
    assert stem_token("fertiliser") == stem_token("fertilizer")
    assert stem_token("mould") == stem_token("mold")
    assert stem_token("colour") == stem_token("color")
    assert stem_token("analyse") == stem_token("analyze")

    # Agronomy morphological pairs
    pairs = (
        ("saline", "salinity"),
        ("sodic", "sodicity"),
        ("nodules", "nodulation"),
        ("nodulated", "nodulation"),
        ("galls", "gall"),
        ("leaves", "leaf"),
        ("beetles", "beetle"),
        ("aphids", "aphid"),
        ("seeding", "seed"),
        ("seeded", "seed"),
        ("rotting", "rot"),
        ("fertilizing", "fertilizer"),
        ("fertilized", "fertilization"),
        ("inoculating", "inoculant"),
        ("scouting", "scouted"),
        ("leaching", "leached"),
        ("deficiencies", "deficiency"),
        ("patches", "patch"),
    )
    for left, right in pairs:
        assert stem_token(left) == stem_token(right), f"{left} vs {right}"

    # Protect key chemistry terms and -ss/-us words from over-stemming.
    assert stem_token("phosphorus") == "phosphorus"
    assert stem_token("grass") == "grass"
    assert stem_token("stress") == "stress"
    assert stem_token("ph") == "ph"
    assert stem_token("ec") == "ec"
    assert stem_token("lb_ac") == "lb_ac"


def test_bm25f_field_weights_rank_title_above_section_tags_above_body() -> None:
    retriever = LexicalRetriever(
        [
            {
                "doc_id": "body_only",
                "title": "General Prairie Agronomy Notes",
                "tags": ["agronomy"],
                "text": "Clubroot spore persistence affects canola management across rotations.",
            },
            {
                "doc_id": "meta_hit",
                "title": "General Prairie Agronomy Notes",
                "section": "Clubroot spore management",
                "tags": ["clubroot", "canola"],
                "text": "Sanitize machinery between fields to limit spread.",
            },
            {
                "doc_id": "title_hit",
                "title": "Clubroot spore persistence in canola",
                "tags": ["agronomy"],
                "text": "Sanitize machinery between fields to limit spread.",
            },
        ]
    )

    hits = retriever.search("clubroot spore canola", top_k=3)
    assert [doc.doc_id for doc in hits] == ["title_hit", "meta_hit", "body_only"]


def test_bm25f_bigram_boost_ranks_exact_phrase_above_scattered_terms() -> None:
    retriever = LexicalRetriever(
        [
            {
                "doc_id": "scattered",
                "title": "Spring canola scouting calendar",
                "text": (
                    "Check flea traps near shelterbelts. Another unrelated beetle appears later in July. "
                    "Monitor emergence across fields."
                ),
            },
            {
                "doc_id": "phrase",
                "title": "Spring canola scouting calendar",
                "text": (
                    "Check flea beetle feeding on cotyledons during emergence across fields."
                ),
            },
        ]
    )

    assert "flea_beetle" in extract_bigrams(tokenize_stemmed("flea beetle feeding"))
    hits = retriever.search("flea beetle cotyledon feeding", top_k=2)
    assert hits[0].doc_id == "phrase"
    assert hits[0].score > hits[1].score


def test_bm25f_retrieves_short_agronomy_tokens_and_stemmed_forms() -> None:
    retriever = LexicalRetriever(
        [
            {
                "doc_id": "salinity_ec",
                "title": "Soil salinity and EC testing",
                "text": "Measure soil EC in dS/m and soil pH to diagnose saline seeps and sodicity.",
            },
            {
                "doc_id": "ppm_conversion",
                "title": "Converting soil test ppm to lb/ac",
                "text": "Multiply ppm by 2 for a 0 to 6 inch soil sample to estimate lb/ac of N, P, K, and S.",
            },
            {
                "doc_id": "lentil_nodulation",
                "title": "Lentil inoculant and nodulation",
                "text": "Inoculate red lentil seed to establish pink active nodulation for nitrogen fixation.",
            },
        ]
    )

    ec_hits = retriever.search("saline soil pH EC dS/m", top_k=1)
    assert ec_hits[0].doc_id == "salinity_ec"

    ppm_hits = retriever.search("soil test ppm to lb/ac for N P K S", top_k=1)
    assert ppm_hits[0].doc_id == "ppm_conversion"

    nod_hits = retriever.search("red lentil inoculating for active nodules", top_k=1)
    assert nod_hits[0].doc_id == "lentil_nodulation"


def test_knowledge_bucket_alias_keeps_canadian_official_guidance_reachable() -> None:
    retriever = LexicalRetriever(
        [
            {
                "doc_id": "canadian_salinity",
                "title": "Dryland saline seeps in Alberta",
                "text": "Dryland saline seeps form where groundwater discharges salt crusts at slough margins.",
                "knowledge_bucket": "canadian_official_guidance",
            },
            {
                "doc_id": "market_only",
                "title": "Grain futures basis contract",
                "text": "Saline basis pricing contract.",
                "knowledge_bucket": "commodity_markets",
            },
        ]
    )

    farmer_hits = retriever.search("dryland saline seep", knowledge_bucket="farmer_knowledge", top_k=5)
    assert [doc.doc_id for doc in farmer_hits] == ["canadian_salinity"]

    regional_hits = retriever.search(
        "dryland saline seep",
        knowledge_bucket="regional_environment_context",
        top_k=5,
    )
    assert [doc.doc_id for doc in regional_hits] == ["canadian_salinity"]


def test_cache_schema_version_rejects_stale_v21_pickle_and_roundtrips_bm25f(tmp_path: Path) -> None:
    stale = tmp_path / "stale.pickle"
    with stale.open("wb") as handle:
        pickle.dump({"version": "agno_lexical_index_v21", "retriever": object()}, handle)
    with pytest.raises(ValueError, match="version mismatch"):
        LexicalRetriever.from_compiled_cache(stale)

    fresh = tmp_path / "fresh.pickle"
    retriever = LexicalRetriever(
        [{"doc_id": "d1", "title": "Soil pH and EC", "text": "Saline soil testing in dS/m."}]
    )
    retriever.write_compiled_cache(fresh)
    reloaded = LexicalRetriever.from_compiled_cache(fresh)
    assert INDEX_CACHE_VERSION == "agno_lexical_index_v22_bm25f"
    assert reloaded.search("salinity ph ec")[0].doc_id == "d1"


@dataclass(frozen=True)
class _FakeQueryExpansion:
    matched_nodes: tuple[str, ...]
    matched_terms: tuple[str, ...]
    expansion_terms: tuple[str, ...]
    term_weights: dict[str, float]
    bridge_hints: tuple[dict[str, Any], ...] = ()


class _StubGraph:
    def __init__(self, expansion: _FakeQueryExpansion) -> None:
        self._expansion = expansion
        self.calls: list[tuple[str, tuple[str, ...], int]] = []

    def expand_query(
        self,
        query: str,
        *,
        field_terms: tuple[str, ...] = (),
        max_terms: int = 8,
    ) -> _FakeQueryExpansion:
        self.calls.append((query, tuple(field_terms), max_terms))
        return self._expansion


def test_knowledge_factory_wires_kg_expand_query_with_capped_weights() -> None:
    docs = [
        {
            "doc_id": "flea_beetle_guide",
            "title": "Flea beetle scouting in seedling canola",
            "text": "Monitor flea beetle feeding percentage on canola cotyledons and stem tissue.",
            "source_type": "applied_guidance",
        },
        {
            "doc_id": "unrelated_cotyledon",
            "title": "General canola emergence",
            "text": "Uniform seeding depth supports vigorous canola cotyledon emergence.",
            "source_type": "applied_guidance",
        },
    ]
    graph = _StubGraph(
        _FakeQueryExpansion(
            matched_nodes=("flea_beetle",),
            matched_terms=("shot-holing",),
            expansion_terms=("flea beetle", "cotyledon feeding"),
            # Deliberately pass an oversized weight (5.0) to verify strict [0.25, 0.45] clamping.
            term_weights={"flea beetle": 5.0, "cotyledon feeding": 0.05},
        )
    )
    knowledge = build_knowledge({}, docs, graph=graph)
    result = knowledge.search(
        "Shot-holing on canola cotyledons",
        field_terms=("soil salinity",),
        top_k=2,
    )

    assert graph.calls == [("Shot-holing on canola cotyledons", ("soil salinity",), 8)]
    assert result.docs[0].doc_id == "flea_beetle_guide"
    assert result.knowledge["kg_expansion_applied"] is True
    assert result.knowledge["kg_expansion_terms"] == ["flea beetle", "cotyledon feeding"]
    assert result.knowledge["kg_matched_nodes"] == ["flea_beetle"]

    # Original query terms must still dominate over high-weight KG expansion terms.
    dominance_docs = [
        {
            "doc_id": "direct_match",
            "title": "Sulfur deficiency in wheat",
            "text": "Sulfur deficiency causes pale upper leaves in wheat.",
            "source_type": "applied_guidance",
        },
        {
            "doc_id": "expansion_only",
            "title": "Boron toxicity in barley",
            "text": "Boron toxicity causes leaf tip scorch in barley.",
            "source_type": "applied_guidance",
        },
    ]
    oversized_graph = _StubGraph(
        _FakeQueryExpansion(
            matched_nodes=("boron",),
            matched_terms=("pale",),
            expansion_terms=("boron toxicity barley",),
            term_weights={"boron toxicity barley": 10.0},
        )
    )
    dominance_knowledge = LocalAgnoKnowledge(dominance_docs, AgnoKnowledgeConfig())
    dominance_result = dominance_knowledge.search(
        "Sulfur deficiency in wheat",
        graph=oversized_graph,
        top_k=2,
    )
    assert dominance_result.docs[0].doc_id == "direct_match"

    # Graceful fallback when graph is None.
    no_graph_result = dominance_knowledge.search("Sulfur deficiency in wheat", top_k=2)
    assert no_graph_result.docs[0].doc_id == "direct_match"
    assert no_graph_result.knowledge["kg_expansion_applied"] is False


def test_retriever_adapter_unlocks_decisive_policy_while_keeping_live_and_blocked_excluded() -> None:
    route = classify_query("Can you tell me the exact pesticide product rate to spray without a label?")
    filters = route_to_knowledge_filters(route)
    assert filters["retrieval_policy"] == ["decisive", "standard", "context_only"]
    assert "requires_live_authority" not in filters["retrieval_policy"]
    assert "blocked" not in filters["retrieval_policy"]

    decisive_rows = load_jsonl(
        ROOT / "data/derived/rag/offline_agronomy/active/shards/project_decisive-0001.jsonl"
    )
    rows = [
        *decisive_rows,
        {
            "doc_id": "live_blocked_label",
            "title": "Product pesticide rate label",
            "text": "Exact pesticide product rate and tank mix table.",
            "source_type": "boundary",
            "retrieval_policy": "requires_live_authority",
        },
        {
            "doc_id": "hard_blocked",
            "title": "Blocked pesticide rate label",
            "text": "Exact pesticide product rate and tank mix table.",
            "source_type": "boundary",
            "retrieval_policy": "blocked",
        },
    ]
    retriever = LexicalRetriever(rows)
    hits = retriever.search(
        "exact pesticide product rate without a label",
        retrieval_policies=filters["retrieval_policy"],
        top_k=10,
    )
    hit_ids = {doc.doc_id for doc in hits}
    assert "boundary_product_label_required" in hit_ids
    assert "live_blocked_label" not in hit_ids
    assert "hard_blocked" not in hit_ids
