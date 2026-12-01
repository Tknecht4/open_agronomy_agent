from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agronomy_agent.agno_runtime.knowledge_graph import (
    GRAPH_MANIFEST_SCHEMA_VERSION,
    GraphManifest,
    GraphSpec as RuntimeGraphSpec,
    GraphValidationError,
    KnowledgeGraph,
    QueryExpansion,
    graph_artifact_paths,
    load_graph_manifests,
    load_graph_specs,
)
from agronomy_agent.agno_runtime.source_ingest import ingest_soilwise
from agronomy_agent.capability_registry import (
    GRAPH_REGISTRY_SCHEMA_VERSION,
    GraphSpec as RegistryGraphSpec,
)
from agronomy_agent.evals import build_rag_artifact_identity
from agronomy_agent.evidence_contracts import capability_evidence_from_records, sha256_text, canonical_json


REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_graph(
    path: Path,
    *,
    nodes: list[dict] | None = None,
    edges: list[dict] | None = None,
) -> Path:
    path.write_text(
        json.dumps(
            {
                "nodes": nodes
                if nodes is not None
                else [
                    {
                        "id": "soil_n",
                        "name": "soil nitrogen",
                        "kind": "nutrient",
                        "description": "Nitrogen in soil.",
                        "aliases": ["N"],
                    }
                ],
                "edges": edges if edges is not None else [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_manifest(
    graph_path: Path,
    *,
    graph_id: str,
    priority: int = 10,
    collision_policy: str = "error",
    relations: list[str] | None = None,
    source: str = "https://example.test/graph",
    extra: dict | None = None,
) -> Path:
    payload = {
        "schema_version": GRAPH_MANIFEST_SCHEMA_VERSION,
        "graph_id": graph_id,
        "version": "1.0.0",
        "data_path": graph_path.name,
        "namespaces": ["soil_health"],
        "source": source,
        "license": "CC-BY-4.0",
        "sha256": hashlib.sha256(graph_path.read_bytes()).hexdigest(),
        "authority_role": "vocabulary_hint",
        "priority": priority,
        "collision_policy": collision_policy,
        "relation_vocabulary": relations or ["related_to"],
    }
    payload.update(extra or {})
    manifest_path = graph_path.with_name(f"{graph_path.stem}.manifest.json")
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    return manifest_path


def test_missing_configured_graph_fails_closed(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"

    with pytest.raises(GraphValidationError, match="does not exist"):
        KnowledgeGraph.from_paths([missing])


def test_runtime_strict_mode_requires_a_manifest(tmp_path: Path) -> None:
    graph_path = _write_graph(tmp_path / "graph.json")

    with pytest.raises(GraphValidationError, match="requires provenance manifest"):
        KnowledgeGraph.from_paths([graph_path], require_manifests=True)


def test_manifest_checksum_is_verified_before_graph_load(tmp_path: Path) -> None:
    graph_path = _write_graph(tmp_path / "graph.json")
    _write_manifest(graph_path, graph_id="test.checksum")
    graph_path.write_text('{"nodes": [], "edges": []}', encoding="utf-8")

    with pytest.raises(GraphValidationError, match="checksum mismatch"):
        KnowledgeGraph.from_paths([graph_path], require_manifests=True)


@pytest.mark.parametrize(
    ("nodes", "edges", "message"),
    [
        ([{"id": "x", "kind": "concept"}], [], "name must be a non-empty string"),
        (
            [{"id": "x", "name": "X", "kind": "concept", "aliases": "not-an-array"}],
            [],
            "aliases must be an array of strings",
        ),
        (
            [{"id": "x", "name": "X", "kind": "concept"}],
            [{"source": "x", "target": "x", "relation": "NOT VALID"}],
            "invalid relation",
        ),
    ],
)
def test_malformed_nodes_and_edges_fail_validation(
    tmp_path: Path,
    nodes: list[dict],
    edges: list[dict],
    message: str,
) -> None:
    graph_path = _write_graph(tmp_path / "graph.json", nodes=nodes, edges=edges)

    with pytest.raises(GraphValidationError, match=message):
        KnowledgeGraph.from_paths([graph_path])


def test_dangling_edges_fail_after_bundle_composition(tmp_path: Path) -> None:
    graph_path = _write_graph(
        tmp_path / "graph.json",
        edges=[{"source": "soil_n", "target": "missing", "relation": "related_to"}],
    )

    with pytest.raises(GraphValidationError, match="dangling edge"):
        KnowledgeGraph.from_paths([graph_path])


def test_manifest_relation_vocabulary_and_node_namespaces_are_enforced(tmp_path: Path) -> None:
    graph_path = _write_graph(
        tmp_path / "graph.json",
        nodes=[
            {
                "id": "soil_n",
                "name": "soil nitrogen",
                "kind": "nutrient",
                "aliases": [],
                "namespaces": ["plant_health"],
            }
        ],
        edges=[{"source": "soil_n", "target": "soil_n", "relation": "broader"}],
    )
    _write_manifest(graph_path, graph_id="test.declarations", relations=["related_to"])

    with pytest.raises(GraphValidationError, match="namespaces absent from manifest"):
        KnowledgeGraph.from_paths([graph_path], require_manifests=True)

    payload = json.loads(graph_path.read_text(encoding="utf-8"))
    payload["nodes"][0]["namespaces"] = ["soil_health"]
    graph_path.write_text(json.dumps(payload), encoding="utf-8")
    _write_manifest(graph_path, graph_id="test.declarations", relations=["related_to"])

    with pytest.raises(GraphValidationError, match="absent from manifest relation_vocabulary"):
        KnowledgeGraph.from_paths([graph_path], require_manifests=True)


def test_duplicate_node_ids_require_shared_declared_collision_policy(tmp_path: Path) -> None:
    first = _write_graph(tmp_path / "first.json")
    second = _write_graph(tmp_path / "second.json")
    _write_manifest(first, graph_id="test.first")
    _write_manifest(second, graph_id="test.second")

    with pytest.raises(GraphValidationError, match="without shared precedence policy"):
        KnowledgeGraph.from_paths([first, second], require_manifests=True)


def test_declared_priority_is_deterministic_independent_of_path_order(tmp_path: Path) -> None:
    low = _write_graph(
        tmp_path / "low.json",
        nodes=[{"id": "shared", "name": "low", "kind": "concept", "aliases": []}],
    )
    high = _write_graph(
        tmp_path / "high.json",
        nodes=[
            {"id": "shared", "name": "high", "kind": "concept", "aliases": []},
            {"id": "high_target", "name": "winner target", "kind": "concept", "aliases": []},
        ],
        edges=[{"source": "shared", "target": "high_target", "relation": "related_to"}],
    )
    _write_manifest(low, graph_id="test.low", priority=10, collision_policy="prefer_higher_priority")
    _write_manifest(high, graph_id="test.high", priority=20, collision_policy="prefer_higher_priority")

    forward = KnowledgeGraph.from_paths([low, high], require_manifests=True)
    reverse = KnowledgeGraph.from_paths([high, low], require_manifests=True)

    assert forward.nodes["shared"]["name"] == "high"
    assert reverse.nodes["shared"]["name"] == "high"
    assert forward.lookup_names(["high"])[0].graph_id == "test.high"
    assert forward.edges == reverse.edges == [
        {"source": "shared", "target": "high_target", "relation": "related_to"}
    ]
    assert forward.catalog() == reverse.catalog()


@pytest.mark.parametrize(
    "edge",
    (
        {"source": "shared", "target": "low_target", "relation": "related_to"},
        {"source": "low_target", "target": "shared", "relation": "related_to"},
    ),
)
def test_losing_graph_edge_cannot_reattach_to_semantically_different_winner(
    tmp_path: Path,
    edge: dict[str, str],
) -> None:
    low = _write_graph(
        tmp_path / "low.json",
        nodes=[
            {
                "id": "shared",
                "name": "fungal disease",
                "kind": "plant_health_condition",
                "aliases": [],
            },
            {
                "id": "low_target",
                "name": "fungicide response",
                "kind": "management_action",
                "aliases": [],
            },
        ],
        edges=[edge],
    )
    high = _write_graph(
        tmp_path / "high.json",
        nodes=[
            {
                "id": "shared",
                "name": "soil nitrogen",
                "kind": "nutrient",
                "aliases": [],
            }
        ],
    )
    _write_manifest(
        low,
        graph_id="test.low",
        priority=10,
        collision_policy="prefer_higher_priority",
    )
    _write_manifest(
        high,
        graph_id="test.high",
        priority=20,
        collision_policy="prefer_higher_priority",
    )

    errors: list[str] = []
    for graph_paths in ([low, high], [high, low]):
        with pytest.raises(
            GraphValidationError,
            match=(
                "edge in losing graph 'test.low' would reattach a collided node.*"
                "'shared' -> winner 'test.high'.*do not declare identity equivalence"
            ),
        ) as exc_info:
            KnowledgeGraph.from_paths(graph_paths, require_manifests=True)
        errors.append(str(exc_info.value))

    assert errors[0] == errors[1]


def test_equal_priority_collision_is_rejected_as_ambiguous(tmp_path: Path) -> None:
    first = _write_graph(tmp_path / "first.json")
    second = _write_graph(tmp_path / "second.json")
    _write_manifest(first, graph_id="test.first", collision_policy="prefer_higher_priority")
    _write_manifest(second, graph_id="test.second", collision_policy="prefer_higher_priority")

    with pytest.raises(GraphValidationError, match="ambiguous priority"):
        KnowledgeGraph.from_paths([first, second], require_manifests=True)


def test_graph_hit_preserves_origin_and_relation_path(tmp_path: Path) -> None:
    graph_path = _write_graph(
        tmp_path / "graph.json",
        nodes=[
            {"id": "a", "name": "alpha", "kind": "concept", "aliases": []},
            {"id": "b", "name": "beta", "kind": "concept", "aliases": []},
        ],
        edges=[{"source": "a", "target": "b", "relation": "related_to"}],
    )
    _write_manifest(graph_path, graph_id="test.provenance", source="https://example.test/source")

    hit = KnowledgeGraph.from_paths([graph_path], require_manifests=True).lookup_names(["alpha"])[0]

    assert hit.graph_id == "test.provenance"
    assert hit.graph_version == "1.0.0"
    assert hit.graph_source == "https://example.test/source"
    assert hit.graph_license == "CC-BY-4.0"
    assert len(hit.graph_sha256) == 64
    assert hit.authority_role == "vocabulary_hint"
    assert hit.relation_paths == ("test.provenance:a-[related_to]->b",)


def test_graph_capability_payload_hash_is_distinct_from_source_graph_hash(tmp_path: Path) -> None:
    graph_path = _write_graph(
        tmp_path / "graph.json",
        nodes=[
            {"id": "a", "name": "alpha", "kind": "concept", "aliases": []},
            {"id": "b", "name": "beta", "kind": "concept", "aliases": []},
        ],
    )
    _write_manifest(graph_path, graph_id="test.payload")
    graph = KnowledgeGraph.from_paths([graph_path], require_manifests=True)
    first, second = graph.lookup_names(["alpha", "beta"])

    def record(hit):  # noqa: ANN001, ANN202
        payload = {"node_id": hit.node_id, "evidence": hit.evidence}
        return {
            "evidence_kind": "graph_assertion",
            "capability_id": hit.graph_id,
            "capability_version": hit.graph_version,
            "result_id": f"graph_hit:{hit.graph_id}:{hit.node_id}",
            "payload": payload,
            "graph_sha256": hit.graph_sha256,
        }

    evidence = capability_evidence_from_records((record(first), record(second)))

    assert evidence[0].record["graph_sha256"] == evidence[1].record["graph_sha256"]
    assert evidence[0].payload_sha256 != evidence[1].payload_sha256
    assert evidence[0].payload_sha256 == sha256_text(canonical_json(evidence[0].record["payload"]))


def test_active_graph_bundle_has_manifests_and_preserves_retrieval_behavior() -> None:
    graph_paths = [
        REPO_ROOT / "data/seed/agronomy_knowledge_graph.json",
        REPO_ROOT / "data/derived/rag/soilwise_knowledge_graph.json",
    ]

    artifacts = graph_artifact_paths(graph_paths, require_manifests=True)
    graph = KnowledgeGraph.from_paths(graph_paths, require_manifests=True)
    hits = graph.search("gray leaf spot", namespaces=["plant_health"])

    assert len(artifacts) == 4
    assert {spec.graph_id for spec in graph.graph_specs} == {
        "open_agronomy.curated_seed",
        "soilwise.soil_health",
    }
    assert [entry["graph_id"] for entry in graph.catalog()] == [
        "open_agronomy.curated_seed",
        "soilwise.soil_health",
    ]
    assert all(entry["manifest_declared"] for entry in graph.catalog())
    assert hits[0].node_id == "disease_gls"
    assert hits[0].graph_id == "open_agronomy.curated_seed"


def test_runtime_graph_manifests_adapt_to_the_canonical_registry_contract() -> None:
    graph_paths = [
        REPO_ROOT / "data/seed/agronomy_knowledge_graph.json",
        REPO_ROOT / "data/derived/rag/soilwise_knowledge_graph.json",
    ]

    manifests = load_graph_manifests(graph_paths, require_manifests=True)
    specs = load_graph_specs(graph_paths, require_manifests=True)
    graph = KnowledgeGraph.from_paths(graph_paths, require_manifests=True)

    assert RuntimeGraphSpec is RegistryGraphSpec
    assert all(isinstance(manifest, GraphManifest) for manifest in manifests)
    assert all(isinstance(spec, RegistryGraphSpec) for spec in specs)
    assert graph.graph_specs == specs
    assert graph.registry_catalog() == {
        "schema_version": GRAPH_REGISTRY_SCHEMA_VERSION,
        "graph_count": 2,
        "graphs": [spec.as_record() for spec in specs],
    }

    manifests_by_id = {manifest.graph_id: manifest for manifest in manifests}
    catalog_by_id = {row["graph_id"]: row for row in graph.catalog()}
    for spec in specs:
        manifest = manifests_by_id[spec.graph_id]
        row = catalog_by_id[spec.graph_id]
        assert spec.checksum == manifest.sha256 == row["checksum"] == row["sha256"]
        assert spec.merge_priority == manifest.priority == row["merge_priority"] == row["priority"]
        assert spec.relation_vocabulary == manifest.relation_vocabulary
        assert spec.manifest_declared is manifest.manifest_declared is True
        assert spec.paths == (
            manifest.data_path.as_posix(),
            manifest.manifest_path.as_posix(),
        )


def test_evaluation_identity_binds_active_graph_manifests() -> None:
    class Resources:
        rag_config = {
            "retrieval": {
                "corpus_paths": [],
                "graph_paths": [
                    "data/seed/agronomy_knowledge_graph.json",
                    "data/derived/rag/soilwise_knowledge_graph.json",
                ],
                "require_graph_manifests": True,
            }
        }

    records = build_rag_artifact_identity(Resources())

    assert [record["kind"] for record in records] == [
        "graph",
        "graph_manifest",
        "graph",
        "graph_manifest",
    ]



def test_scoped_graph_requires_literal_crop_and_measurement_intent(tmp_path):
    node = {"id": "wheat_yield", "name": "wheat grain yield measurement", "kind": "variable",
            "description": "Wheat grain yield per plot and moisture basis.",
            "query_scope": [["wheat"], ["measurement", "units", "per plot", "moisture"]]}
    path = _write_graph(tmp_path / "scoped.json", nodes=[node])
    graph = KnowledgeGraph(path)
    assert graph.search("Compare wheat grain yield per plot with hectare units")
    assert not graph.search("Compare feed moisture", query_expansion=["wheat grain yield measurement"])
    assert not graph.search("When should I sow wheat?", query_expansion=["measurement units"])
    assert not graph.lookup_names(["grain yield"])
    assert graph.lookup_names(["wheat grain yield measurement"])
    # Focus queries and mapped concept names cannot authorize scope that is
    # absent from the original grower request.
    assert not graph.search("wheat grain yield measurement", scope_query="Compare feed moisture")
    assert not graph.lookup_names(["wheat grain yield measurement"], scope_query="Compare feed moisture")
    assert not graph.search("wheat grain yield measurement", scope_query="")
    assert graph.search("grain yield", scope_query="Compare wheat moisture units")
    assert graph.lookup_names(["wheat grain yield measurement"], scope_query="Compare wheat moisture units")


@pytest.mark.parametrize("scope", [None, [], [[], ["wheat"]], [[""]], ["wheat"]])
def test_malformed_graph_query_scope_is_rejected(tmp_path, scope):
    path = _write_graph(tmp_path / "bad_scope.json", nodes=[
        {"id": "x", "name": "wheat", "kind": "crop", "query_scope": scope}])
    with pytest.raises(GraphValidationError, match="query_scope"):
        KnowledgeGraph(path)


def test_graph_edge_cannot_leak_restricted_neighbor(tmp_path):
    path = _write_graph(tmp_path / "scope_edge.json", nodes=[
        {"id": "a", "name": "soil", "kind": "topic"},
        {"id": "b", "name": "wheat units", "kind": "variable", "query_scope": [["wheat"], ["units"]]}],
        edges=[{"source": "a", "target": "b", "relation": "related_to"}])
    with pytest.raises(GraphValidationError, match="query scopes"):
        KnowledgeGraph(path)


def _active_graph() -> KnowledgeGraph:
    return KnowledgeGraph.from_paths(
        [
            REPO_ROOT / "data/seed/agronomy_knowledge_graph.json",
            REPO_ROOT / "data/derived/rag/soilwise_knowledge_graph.json",
        ],
        require_manifests=True,
    )


def test_soilwise_kg_preserves_typed_predicates_connectivity_and_structured_external_links() -> None:
    graph_path = REPO_ROOT / "data/derived/rag/soilwise_knowledge_graph.json"
    manifest_path = REPO_ROOT / "data/derived/rag/soilwise_knowledge_graph.manifest.json"
    payload = json.loads(graph_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    nodes = payload["nodes"]
    edges = payload["edges"]
    assert len(nodes) >= 1700
    assert len(edges) >= 3500

    # Connectivity must be dramatically higher than the legacy 60.9% isolated baseline.
    adj = {node["id"]: set() for node in nodes}
    for edge in edges:
        adj[edge["source"]].add(edge["target"])
        adj[edge["target"]].add(edge["source"])
    isolated_ratio = sum(1 for nbrs in adj.values() if not nbrs) / len(nodes)
    assert isolated_ratio < 0.20

    # Typed semantic relations from Agrontology, OBO RO, and she: are preserved.
    rel_vocab = set(manifest["relation_vocabulary"])
    for expected_rel in (
        "broader",
        "narrower",
        "related_to",
        "affects",
        "causes",
        "has_component",
        "part_of",
        "negatively_regulates",
        "positively_regulates",
        "sequesters",
        "has_equilibrium_with",
        "is_used_in",
    ):
        assert expected_rel in rel_vocab

    assert manifest["authority_role"] == "vocabulary_hint"

    # Structured external_links exist and raw mangled URI prose is gone.
    ext_nodes = [node for node in nodes if node.get("external_links")]
    assert len(ext_nodes) >= 400
    sample_link = ext_nodes[0]["external_links"][0]
    assert {"vocab", "id", "uri"}.issubset(sample_link)
    assert all("External vocabulary links:" not in node.get("description", "") for node in nodes)


def test_curated_seed_kg_preserves_legacy_ids_and_substantive_canadian_coverage() -> None:
    payload = json.loads(
        (REPO_ROOT / "data/seed/agronomy_knowledge_graph.json").read_text(encoding="utf-8")
    )
    nodes = payload["nodes"]
    edges = payload["edges"]
    node_ids = {node["id"] for node in nodes}

    assert 90 <= len(nodes) <= 130
    legacy_ids = {
        "crop_corn",
        "crop_soybean",
        "nutrient_n",
        "nutrient_p",
        "soil_ph",
        "constraint_label",
        "constraint_weather",
        "disease_gls",
        "issue_idc",
        "workflow_vra",
    }
    assert legacy_ids.issubset(node_ids)

    adj = {node["id"]: set() for node in nodes}
    for edge in edges:
        adj[edge["source"]].add(edge["target"])
        adj[edge["target"]].add(edge["source"])
    assert all(adj.values())
    assert all(len(node.get("description", "").split()) >= 8 for node in nodes)


@pytest.mark.parametrize(
    ("query", "expected_node", "expected_term"),
    [
        ("shot-holing on canola cotyledons", "pest_flea_beetle", "flea beetle"),
        ("white salt crust around slough rings", "soil_salinity", "soil salinity"),
        ("slough rings expanding in dryland field", "soil_dryland_saline_seep", "dryland saline seep"),
        ("swollen root galls on canola roots", "disease_clubroot", "clubroot"),
        ("bleached heads with pink spores on wheat head", "disease_fusarium_head_blight", "fusarium head blight"),
        ("bleached stems with hard black sclerotia", "disease_sclerotinia", "sclerotinia stem rot"),
        ("blackened crown and stem canker in canola", "disease_blackleg", "blackleg"),
        ("yellow lower leaves in spring wheat", "issue_nitrogen_deficiency", "nitrogen deficiency"),
        ("soil lab report shows EC 5.2 dS/m", "soil_electrical_conductivity", "electrical conductivity"),
        ("high SAR and surface crusting on clay soil", "soil_sar", "sodium adsorption ratio"),
        ("checking pea nodules after granular inoculant", "bio_rhizobium_nodulation", "rhizobium nodulation"),
        ("calculating seeding rate from TKW", "mgmt_seeding_rate_tkw", "thousand kernel weight"),
    ],
)
def test_expand_query_resolves_grower_symptoms_and_aliases_with_bounded_weights(
    query: str,
    expected_node: str,
    expected_term: str,
) -> None:
    graph = _active_graph()
    result = graph.expand_query(query, max_terms=8)

    assert isinstance(result, QueryExpansion)
    assert expected_node in result.matched_nodes
    assert expected_term in result.expansion_terms
    assert len(result.expansion_terms) <= 8
    assert set(result.term_weights) == set(result.expansion_terms)
    assert all(0.25 <= weight <= 0.45 for weight in result.term_weights.values())
    assert result.bridge_hints


def test_expand_query_suppresses_generic_words_and_respects_budget() -> None:
    graph = _active_graph()

    generic = graph.expand_query("How should I manage soil and water in my field crop?")
    assert generic.matched_nodes == ()
    assert generic.expansion_terms == ()
    assert generic.term_weights == {}
    assert generic.bridge_hints == ()

    capped = graph.expand_query(
        "white salt crust around slough rings with high EC and SAR",
        max_terms=3,
    )
    assert len(capped.expansion_terms) == 3
    assert len(capped.term_weights) == 3


def test_expand_query_and_lookup_support_bilingual_french_terms() -> None:
    graph = _active_graph()

    fr_expansion = graph.expand_query("salinité du sol et conductivité électrique dans le blé de printemps")
    assert "soil_salinity" in fr_expansion.matched_nodes
    assert "soil_electrical_conductivity" in fr_expansion.matched_nodes
    assert "soil salinity" in fr_expansion.expansion_terms
    assert "electrical conductivity" in fr_expansion.expansion_terms

    # Accent-folded French query matches identically.
    folded = graph.expand_query("altise des cruciferes dans le canola")
    assert "pest_flea_beetle" in folded.matched_nodes
    assert "flea beetle" in folded.expansion_terms

    lookup_hits = graph.lookup_names(["salinité du sol", "hernie des crucifères"])
    assert {"soil_salinity", "disease_clubroot"}.issubset({hit.node_id for hit in lookup_hits})


def test_expand_query_field_terms_bridge_produces_substantive_hints_and_priority_order() -> None:
    graph = _active_graph()
    dss_terms = (
        "soil salinity",
        "poor drainage",
        "electrical conductivity",
        "cation exchange capacity",
        "soil pH",
    )
    expansion = graph.expand_query("What crop fits this field?", field_terms=dss_terms, max_terms=8)

    assert len(expansion.expansion_terms) <= 8
    assert expansion.bridge_hints
    for hint in expansion.bridge_hints:
        assert hint["description"]
        assert hint["description"].strip().casefold() != hint["name"].strip().casefold()
        assert hint["graph_id"] == "open_agronomy.curated_seed"

    # Direct lookup_names prioritizes curated seed (100) ahead of SoilWise (50).
    ph_hits = graph.lookup_names(["soil pH"])
    assert ph_hits[0].graph_id == "open_agronomy.curated_seed"


def test_expand_query_enforces_query_scope_and_skips_bare_stub_bridge_hints(tmp_path: Path) -> None:
    graph_path = _write_graph(
        tmp_path / "scoped_and_stub.json",
        nodes=[
            {
                "id": "stub_node",
                "name": "silt loam",
                "kind": "soil health concept",
                "description": "silt loam",
                "aliases": [],
            },
            {
                "id": "scoped_node",
                "name": "wheat grain yield measurement",
                "kind": "variable",
                "description": "Wheat grain yield per plot adjusted to standard moisture basis.",
                "aliases": ["grain yield basis"],
                "query_scope": [["wheat"], ["moisture"]],
            },
        ],
    )
    graph = KnowledgeGraph(graph_path)

    stub_res = graph.expand_query("silt loam texture")
    assert stub_res.matched_nodes == ("stub_node",)
    assert stub_res.bridge_hints == ()

    blocked = graph.expand_query("grain yield basis", scope_query="Compare feed moisture")
    assert blocked.matched_nodes == ()
    allowed = graph.expand_query("grain yield basis", scope_query="Compare wheat moisture")
    assert allowed.matched_nodes == ("scoped_node",)


def test_ingest_soilwise_preserves_typed_predicates_french_labels_and_clean_corpus(tmp_path: Path) -> None:
    pytest.importorskip("rdflib")
    ttl_path = tmp_path / "sample_soilwise.ttl"
    ttl_path.write_text(
        """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix agrontology: <http://aims.fao.org/aos/agrontology#> .
@prefix obo: <http://purl.obolibrary.org/obo/> .
@prefix she: <https://soilwise-he.github.io/soil-health#> .
@prefix agrovoc: <http://aims.fao.org/aos/agrovoc/> .

she:SoilSalinity a skos:Concept ;
    skos:prefLabel "soil salinity"@en, "salinité du sol"@fr ;
    skos:altLabel "saline soil"@en, "sol salin"@fr ;
    skos:definition "Accumulation of soluble salts in the root zone limiting plant water uptake."@en ;
    skos:exactMatch agrovoc:c_33934 ;
    agrontology:affects she:CropYield ;
    obo:RO_0002212 she:SoilMicrobes ;
    she:hasEquilibriumWith she:SoilSolutionIons .

she:CropYield a skos:Concept ;
    skos:prefLabel "crop yield"@en ;
    she:sequesters she:SoilCarbon .

she:SoilMicrobes a skos:Concept ;
    skos:prefLabel "soil microbes"@en .

she:SoilSolutionIons a skos:Concept ;
    skos:prefLabel "soil solution ions"@en .

she:SoilCarbon a skos:Concept ;
    skos:prefLabel "soil carbon"@en .
""".strip()
        + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    summary = ingest_soilwise(
        {
            "id": "soilwise_test",
            "url": "https://example.test/soil_health_KG.ttl",
            "local_path": str(ttl_path),
            "record_url": "https://zenodo.org/records/15593868",
            "license": "CC-BY-4.0",
        },
        tmp_path,
        out_dir,
        emit_corpus=True,
    )

    assert summary["nodes"] == 5
    assert summary["edges"] == 4
    # Only the 1 concept with a substantive definition is exported to corpus (never bare stubs).
    assert summary["docs"] == 1
    assert {"affects", "negatively_regulates", "has_equilibrium_with", "sequesters"}.issubset(
        set(summary["relation_vocabulary"])
    )

    loaded = KnowledgeGraph.from_paths([Path(summary["graph"])], require_manifests=True)
    salinity_hits = loaded.lookup_names(["salinité du sol"])
    assert len(salinity_hits) == 1
    node = loaded.nodes[salinity_hits[0].node_id]
    assert node["name"] == "soil salinity"
    assert node["labels_fr"] == ["salinité du sol"]
    assert node["aliases_fr"] == ["sol salin"]
    assert node["external_links"] == [
        {
            "vocab": "agrovoc",
            "id": "c_33934",
            "uri": "http://aims.fao.org/aos/agrovoc/c_33934",
            "match_type": "exact",
        }
    ]
    assert "External vocabulary links:" not in node["description"]


@pytest.mark.parametrize(
    ("bad_node", "message"),
    [
        ({"id": "x", "name": "X", "kind": "concept", "labels_fr": "sol"}, "labels_fr must be an array"),
        ({"id": "x", "name": "X", "kind": "concept", "aliases_fr": [123]}, "aliases_fr must be an array"),
        (
            {"id": "x", "name": "X", "kind": "concept", "external_links": [{"vocab": "agrovoc"}]},
            "external_links must be an array of objects",
        ),
    ],
)
def test_malformed_bilingual_and_external_link_fields_fail_validation(
    tmp_path: Path,
    bad_node: dict,
    message: str,
) -> None:
    graph_path = _write_graph(tmp_path / "bad_meta.json", nodes=[bad_node])
    with pytest.raises(GraphValidationError, match=message):
        KnowledgeGraph.from_paths([graph_path])
