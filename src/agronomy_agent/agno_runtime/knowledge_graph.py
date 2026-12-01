from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from agronomy_agent.agno_runtime.local_index import infer_namespaces, tokenize
from agronomy_agent.capability_registry import GraphRegistry, GraphSpec

GRAPH_MANIFEST_SCHEMA_VERSION = "open_agronomy_agent.knowledge_graph_manifest.v1"
GRAPH_AUTHORITY_ROLES = frozenset({"vocabulary_hint", "regional_context", "decision_evidence"})
GRAPH_COLLISION_POLICIES = frozenset({"error", "prefer_higher_priority"})

_GRAPH_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_:-]*$")
_RELATION_RE = re.compile(r"^[a-z][a-z0-9_:-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GRAPH_MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "graph_id",
        "version",
        "data_path",
        "namespaces",
        "source",
        "license",
        "sha256",
        "authority_role",
        "priority",
        "collision_policy",
        "relation_vocabulary",
    }
)

GRAPH_QUERY_STOPWORDS = {
    "after",
    "before",
    "check",
    "checked",
    "crop",
    "grower",
    "goal",
    "method",
    "recommend",
    "recommending",
    "soil",
    "suspects",
    "yield",
}
NUTRIENT_TOKENS = {
    "boron",
    "calcium",
    "copper",
    "iron",
    "magnesium",
    "manganese",
    "molybdenum",
    "nitrogen",
    "phosphorus",
    "potassium",
    "sulfate",
    "sulfur",
    "zinc",
}
CROP_TOKENS = {"corn", "maize", "soybean", "wheat", "canola", "barley", "rice", "oats", "lentil", "flax", "alfalfa", "pea"}

_GENERIC_UNIGRAM_BLOCKLIST = frozenset(
    {
        "action",
        "activity",
        "air",
        "amount",
        "apply",
        "area",
        "areas",
        "change",
        "changes",
        "check",
        "cold",
        "condition",
        "conditions",
        "control",
        "crop",
        "crops",
        "data",
        "depth",
        "dry",
        "effect",
        "effects",
        "factor",
        "factors",
        "field",
        "fields",
        "form",
        "forms",
        "function",
        "functions",
        "grain",
        "growth",
        "head",
        "health",
        "high",
        "human",
        "impact",
        "impacts",
        "indicator",
        "indicators",
        "input",
        "inputs",
        "label",
        "land",
        "layer",
        "layers",
        "leaf",
        "leaves",
        "level",
        "levels",
        "loss",
        "losses",
        "low",
        "management",
        "mass",
        "method",
        "methods",
        "natural",
        "output",
        "outputs",
        "parameter",
        "parameters",
        "plant",
        "plants",
        "pod",
        "pods",
        "practice",
        "practices",
        "process",
        "processes",
        "property",
        "properties",
        "quality",
        "rain",
        "rate",
        "rates",
        "risk",
        "root",
        "roots",
        "sample",
        "seed",
        "seeds",
        "site",
        "sites",
        "size",
        "soil",
        "soils",
        "spray",
        "state",
        "status",
        "stem",
        "stems",
        "stress",
        "system",
        "systems",
        "test",
        "time",
        "type",
        "types",
        "use",
        "uses",
        "value",
        "values",
        "warm",
        "water",
        "weight",
        "wet",
        "wind",
        "yield",
        "yields",
    }
)
_GENERIC_EXPANSION_TARGETS = frozenset(
    {
        "action",
        "agricultural soils",
        "air quality",
        "climate",
        "climate change",
        "cropland",
        "crop yields",
        "derived soil properties",
        "ecosystem services",
        "ecosystems",
        "eu policies",
        "europe",
        "field",
        "food production",
        "food security",
        "healthy soils",
        "human activities",
        "human health",
        "land use",
        "land uses",
        "member states",
        "natural factors",
        "observable soil properties",
        "physico chemical processes",
        "plant health",
        "sites",
        "soil",
        "soil attributes",
        "soil chemical properties",
        "soil degradation",
        "soil degradation process",
        "soil function indicators",
        "soil functions",
        "soil health",
        "soil physical properties",
        "soil properties",
        "soil quality",
        "soil services",
        "soil threat indicators",
        "soils",
        "time",
        "water",
        "water quality",
        "water security",
    }
)
_EXACT_SHORT_AGRONOMY_TOKENS = frozenset(
    {"4r", "cec", "don", "ds/m", "ec", "ece", "esp", "fdk", "fhb", "gls", "idc", "ipm", "ph", "phi", "sar", "soc", "som", "tkw", "uan", "vra"}
)
_CASE_SENSITIVE_ELEMENT_SYMBOLS = frozenset({"B", "Cu", "Fe", "K", "N", "P", "S", "Zn"})
_EXPANSION_RELATION_WEIGHTS: dict[str, float] = {
    "indicates": 0.38,
    "measured_by": 0.38,
    "measures": 0.38,
    "causes": 0.36,
    "caused_by": 0.36,
    "managed_by": 0.36,
    "affects": 0.32,
    "risk_increases_with": 0.32,
    "narrower": 0.32,
    "interpretation_depends_on": 0.30,
    "requires_fertility_planning_for": 0.30,
    "requires": 0.30,
    "related_to": 0.28,
    "broader": 0.26,
    "supports": 0.26,
    "depends_on": 0.26,
    "influences": 0.26,
    "negatively_regulates": 0.26,
    "positively_regulates": 0.26,
    "has_component": 0.26,
    "part_of": 0.26,
    "can_be_affected_by": 0.25,
    "can_generate_prescription_for": 0.28,
}
_PHRASE_TOKEN_RE = re.compile(r"[a-z0-9]+(?:/[a-z0-9]+)?")
_RAW_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+|/[A-Za-z0-9]+)?")
_MAX_PHRASE_NGRAM = 6


def _fold_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _normalize_phrase(text: str) -> str:
    folded = _fold_accents(str(text or "")).casefold()
    tokens = _PHRASE_TOKEN_RE.findall(folded)
    return " ".join(tokens)


def _node_has_substantive_description(name: str, description: str) -> bool:
    if not description or not description.strip():
        return False
    cleaned = re.sub(
        r"(?:aliases?|external vocabulary links?):.*$",
        "",
        description,
        flags=re.IGNORECASE,
    )
    name_tokens = {tok for tok in _PHRASE_TOKEN_RE.findall(_fold_accents(name).casefold()) if len(tok) >= 2}
    desc_tokens = [tok for tok in _PHRASE_TOKEN_RE.findall(_fold_accents(cleaned).casefold()) if len(tok) >= 2]
    novel = [tok for tok in desc_tokens if tok not in name_tokens]
    return len(novel) >= 3


@dataclass(frozen=True)
class QueryExpansion:
    matched_nodes: tuple[str, ...]
    matched_terms: tuple[str, ...]
    expansion_terms: tuple[str, ...]
    term_weights: dict[str, float]
    bridge_hints: tuple[dict[str, Any], ...]


class GraphValidationError(ValueError):
    """Raised when graph composition cannot preserve its declared contract."""


@dataclass(frozen=True)
class GraphManifest:
    """Validated runtime manifest and resolved paths for one graph artifact.

    This loader-owned type contains filesystem state. ``GraphSpec`` remains
    the canonical catalog contract and is produced by ``as_graph_spec`` after
    manifest validation succeeds.
    """

    graph_id: str
    version: str
    data_path: Path
    namespaces: tuple[str, ...]
    source: str
    license: str
    sha256: str
    authority_role: str
    priority: int
    collision_policy: str | None
    relation_vocabulary: tuple[str, ...]
    manifest_path: Path | None = None
    manifest_declared: bool = False

    @classmethod
    def from_manifest(
        cls,
        manifest_path: Path,
        *,
        expected_data_path: Path | None = None,
    ) -> "GraphManifest":
        manifest_path = manifest_path.resolve()
        payload = _read_json_object(manifest_path, kind="graph manifest")
        unknown_fields = sorted(set(payload) - _GRAPH_MANIFEST_FIELDS)
        if unknown_fields:
            raise GraphValidationError(f"unknown fields in graph manifest {manifest_path}: {unknown_fields}")
        schema_version = _required_string(payload, "schema_version", manifest_path)
        if schema_version != GRAPH_MANIFEST_SCHEMA_VERSION:
            raise GraphValidationError(
                f"unsupported graph manifest schema {schema_version!r} in {manifest_path}; "
                f"expected {GRAPH_MANIFEST_SCHEMA_VERSION!r}"
            )

        graph_id = _required_string(payload, "graph_id", manifest_path)
        if not _GRAPH_ID_RE.fullmatch(graph_id):
            raise GraphValidationError(f"invalid graph_id {graph_id!r} in {manifest_path}")
        version = _required_string(payload, "version", manifest_path)

        data_value = _required_string(payload, "data_path", manifest_path)
        declared_data_path = Path(data_value)
        if declared_data_path.is_absolute() or ".." in declared_data_path.parts:
            raise GraphValidationError(f"graph manifest data_path must be a safe relative path in {manifest_path}")
        data_path = (manifest_path.parent / declared_data_path).resolve()
        if expected_data_path is not None and data_path != expected_data_path.resolve():
            raise GraphValidationError(
                f"graph manifest {manifest_path} points to {data_path}, "
                f"not configured graph {expected_data_path.resolve()}"
            )
        if not data_path.is_file():
            raise GraphValidationError(f"configured graph data file does not exist: {data_path}")

        namespaces = _required_string_list(payload, "namespaces", manifest_path, pattern=_NAMESPACE_RE)
        source = _required_string(payload, "source", manifest_path)
        license_identifier = _required_string(payload, "license", manifest_path)
        expected_sha256 = _required_string(payload, "sha256", manifest_path).lower()
        if not _SHA256_RE.fullmatch(expected_sha256):
            raise GraphValidationError(f"invalid sha256 in graph manifest {manifest_path}")
        actual_sha256 = _sha256_file(data_path)
        if actual_sha256 != expected_sha256:
            raise GraphValidationError(
                f"graph checksum mismatch for {data_path}: expected {expected_sha256}, observed {actual_sha256}"
            )

        authority_role = _required_string(payload, "authority_role", manifest_path)
        if authority_role not in GRAPH_AUTHORITY_ROLES:
            raise GraphValidationError(
                f"invalid authority_role {authority_role!r} in {manifest_path}; "
                f"expected one of {sorted(GRAPH_AUTHORITY_ROLES)}"
            )
        priority = payload.get("priority")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise GraphValidationError(f"priority must be an integer in graph manifest {manifest_path}")
        collision_policy = _required_string(payload, "collision_policy", manifest_path)
        if collision_policy not in GRAPH_COLLISION_POLICIES:
            raise GraphValidationError(
                f"invalid collision_policy {collision_policy!r} in {manifest_path}; "
                f"expected one of {sorted(GRAPH_COLLISION_POLICIES)}"
            )
        relation_vocabulary = _required_string_list(
            payload,
            "relation_vocabulary",
            manifest_path,
            pattern=_RELATION_RE,
        )
        return cls(
            graph_id=graph_id,
            version=version,
            data_path=data_path,
            namespaces=namespaces,
            source=source,
            license=license_identifier,
            sha256=actual_sha256,
            authority_role=authority_role,
            priority=priority,
            collision_policy=collision_policy,
            relation_vocabulary=relation_vocabulary,
            manifest_path=manifest_path,
            manifest_declared=True,
        )

    @classmethod
    def legacy(cls, data_path: Path) -> "GraphManifest":
        """Create an explicit, non-authoritative compatibility spec.

        Direct callers can still load small, local graph fixtures without a
        manifest. Runtime configurations opt into ``require_manifests`` and
        therefore cannot take this path. Legacy graphs never declare a
        collision policy, so any cross-graph node collision fails closed.
        """

        data_path = data_path.resolve()
        if not data_path.is_file():
            raise GraphValidationError(f"configured graph data file does not exist: {data_path}")
        digest = _sha256_file(data_path)
        slug = re.sub(r"[^a-z0-9._-]+", "-", data_path.stem.casefold()).strip("-._") or "graph"
        return cls(
            graph_id=f"legacy.{slug}.{digest[:12]}",
            version="0",
            data_path=data_path,
            namespaces=(),
            source=f"local-file:{data_path}",
            license="NOASSERTION",
            sha256=digest,
            authority_role="vocabulary_hint",
            priority=0,
            collision_policy=None,
            relation_vocabulary=(),
            manifest_path=None,
            manifest_declared=False,
        )

    def as_graph_spec(self) -> GraphSpec:
        """Adapt validated runtime state to the canonical registry contract."""

        artifact_paths = [self.data_path]
        if self.manifest_path is not None:
            artifact_paths.append(self.manifest_path)
        return GraphSpec(
            graph_id=self.graph_id,
            version=self.version,
            provider_ref="agronomy_agent.agno_runtime.knowledge_graph:KnowledgeGraph",
            paths=tuple(path.as_posix() for path in artifact_paths),
            namespaces=self.namespaces,
            schema_id=(
                GRAPH_MANIFEST_SCHEMA_VERSION
                if self.manifest_declared
                else "open_agronomy_agent.legacy_knowledge_graph.v0"
            ),
            source=self.source,
            license=self.license,
            checksum=self.sha256,
            authority_role=self.authority_role,
            merge_priority=self.priority,
            collision_policy=self.collision_policy or "undeclared",
            relation_vocabulary=self.relation_vocabulary,
            manifest_declared=self.manifest_declared,
        )


@dataclass(frozen=True)
class GraphHit:
    node_id: str
    name: str
    kind: str
    evidence: str
    neighbors: tuple[str, ...]
    namespaces: tuple[str, ...]
    # Defaults preserve compatibility with callers that construct GraphHit
    # directly while ensuring loaded hits carry a complete graph origin.
    graph_id: str = "legacy.unknown"
    graph_version: str = "0"
    graph_source: str = "unknown"
    graph_license: str = "NOASSERTION"
    graph_sha256: str = ""
    authority_role: str = "vocabulary_hint"
    relation_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class _LoadedGraphArtifact:
    manifest: GraphManifest
    nodes: tuple[dict[str, Any], ...]
    edges: tuple[dict[str, str], ...]


def load_graph_manifests(
    paths: Iterable[Path],
    *,
    require_manifests: bool = False,
) -> tuple[GraphManifest, ...]:
    """Resolve graph paths and validate their runtime manifests and checksums."""

    manifests: list[GraphManifest] = []
    for value in paths:
        configured_path = Path(value).resolve()
        if configured_path.name.endswith(".manifest.json"):
            if not configured_path.is_file():
                raise GraphValidationError(f"configured graph manifest does not exist: {configured_path}")
            manifest = GraphManifest.from_manifest(configured_path)
        else:
            if not configured_path.is_file():
                raise GraphValidationError(f"configured graph data file does not exist: {configured_path}")
            sidecar = _manifest_sidecar(configured_path)
            if sidecar.is_file():
                manifest = GraphManifest.from_manifest(sidecar, expected_data_path=configured_path)
            elif require_manifests:
                raise GraphValidationError(
                    f"configured graph {configured_path} requires provenance manifest {sidecar}"
                )
            else:
                manifest = GraphManifest.legacy(configured_path)
        manifests.append(manifest)

    graph_ids: dict[str, Path] = {}
    for manifest in manifests:
        previous = graph_ids.get(manifest.graph_id)
        if previous is not None:
            raise GraphValidationError(
                f"duplicate graph_id {manifest.graph_id!r} in {previous} and "
                f"{manifest.manifest_path or manifest.data_path}"
            )
        graph_ids[manifest.graph_id] = manifest.manifest_path or manifest.data_path
    return tuple(manifests)


def load_graph_specs(paths: Iterable[Path], *, require_manifests: bool = False) -> tuple[GraphSpec, ...]:
    """Load canonical registry specs for validated graph artifacts."""

    registry = GraphRegistry(
        manifest.as_graph_spec()
        for manifest in load_graph_manifests(paths, require_manifests=require_manifests)
    )
    return registry.specs


def graph_artifact_paths(paths: Iterable[Path], *, require_manifests: bool = False) -> tuple[Path, ...]:
    """Return every data and manifest artifact that contributes to a graph bundle."""

    resolved: list[Path] = []
    for manifest in load_graph_manifests(paths, require_manifests=require_manifests):
        resolved.append(manifest.data_path)
        if manifest.manifest_path is not None:
            resolved.append(manifest.manifest_path)
    return tuple(resolved)


class KnowledgeGraph:
    def __init__(self, path: Path, *, require_manifest: bool = False) -> None:
        loaded = self.from_paths([path], require_manifests=require_manifest)
        self.__dict__.update(loaded.__dict__)

    @classmethod
    def from_paths(cls, paths: Iterable[Path], *, require_manifests: bool = False) -> "KnowledgeGraph":
        manifests = load_graph_manifests(paths, require_manifests=require_manifests)
        loaded_graphs = tuple(_load_graph(manifest) for manifest in manifests)
        return cls._compose(loaded_graphs)

    @classmethod
    def _compose(cls, graphs: tuple[_LoadedGraphArtifact, ...]) -> "KnowledgeGraph":
        obj = cls.__new__(cls)
        # Input list order must not be merge authority. Priority and graph ID
        # provide a stable total order, and any collision must be declared.
        ordered = sorted(
            graphs,
            key=lambda graph: (
                -graph.manifest.priority,
                graph.manifest.graph_id,
                graph.manifest.version,
                str(graph.manifest.data_path),
            ),
        )
        obj.graph_manifests = tuple(graph.manifest for graph in ordered)
        obj.graph_registry = GraphRegistry(
            manifest.as_graph_spec() for manifest in obj.graph_manifests
        )
        # Public runtime graph specs now use the canonical registry contract.
        obj.graph_specs = obj.graph_registry.specs
        obj.nodes: dict[str, dict[str, Any]] = {}
        obj.node_origins: dict[str, GraphManifest] = {}
        obj.edges: list[dict[str, str]] = []
        obj.edge_origins: list[GraphManifest] = []

        node_candidates: dict[str, list[tuple[GraphManifest, dict[str, Any]]]] = {}
        losing_collided_nodes: dict[str, dict[str, GraphManifest]] = {}
        for graph in ordered:
            for node in graph.nodes:
                node_candidates.setdefault(node["id"], []).append((graph.manifest, node))

        for node_id, candidates in node_candidates.items():
            if len(candidates) > 1:
                policies = {spec.collision_policy for spec, _ in candidates}
                if policies != {"prefer_higher_priority"}:
                    origins = ", ".join(
                        f"{spec.graph_id}@{spec.version} policy={spec.collision_policy or 'undeclared'}"
                        for spec, _ in candidates
                    )
                    raise GraphValidationError(
                        f"duplicate node id {node_id!r} without shared precedence policy: {origins}"
                    )
                top_priority = candidates[0][0].priority
                if sum(spec.priority == top_priority for spec, _ in candidates) != 1:
                    origins = ", ".join(f"{spec.graph_id} priority={spec.priority}" for spec, _ in candidates)
                    raise GraphValidationError(f"duplicate node id {node_id!r} has ambiguous priority: {origins}")
            winner_spec, winner_node = candidates[0]
            for losing_spec, _ in candidates[1:]:
                losing_collided_nodes.setdefault(losing_spec.graph_id, {})[
                    node_id
                ] = winner_spec
            obj.nodes[node_id] = winner_node
            obj.node_origins[node_id] = winner_spec

        known_node_ids = set(obj.nodes)
        seen_edges: set[tuple[str, str, str, str]] = set()
        for graph in ordered:
            for edge in graph.edges:
                source_id = edge["source"]
                target_id = edge["target"]
                graph_losers = losing_collided_nodes.get(graph.manifest.graph_id, {})
                reattached = {
                    node_id: graph_losers[node_id]
                    for node_id in (source_id, target_id)
                    if node_id in graph_losers
                }
                if reattached:
                    collisions = ", ".join(
                        f"{node_id!r} -> winner {winner.graph_id!r}"
                        for node_id, winner in sorted(reattached.items())
                    )
                    raise GraphValidationError(
                        f"edge in losing graph {graph.manifest.graph_id!r} would reattach "
                        f"a collided node to a different graph identity: {source_id!r} "
                        f"-[{edge['relation']}]-> {target_id!r}; {collisions}; "
                        "graph manifests do not declare identity equivalence"
                    )
                if source_id not in known_node_ids or target_id not in known_node_ids:
                    missing = sorted({value for value in (source_id, target_id) if value not in known_node_ids})
                    raise GraphValidationError(
                        f"dangling edge in graph {graph.manifest.graph_id!r}: "
                        f"{source_id!r} -[{edge['relation']}]-> {target_id!r}; missing {missing}"
                    )
                edge_key = (graph.manifest.graph_id, source_id, edge["relation"], target_id)
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                obj.edges.append(edge)
                obj.edge_origins.append(graph.manifest)
        obj._build_neighbors()
        return obj

    def _build_neighbors(self) -> None:
        self.neighbor_names: dict[str, list[str]] = {node_id: [] for node_id in self.nodes}
        self.relation_paths: dict[str, list[str]] = {node_id: [] for node_id in self.nodes}
        self._outgoing_edges: dict[str, list[tuple[str, str]]] = {node_id: [] for node_id in self.nodes}
        self._incoming_edges: dict[str, list[tuple[str, str]]] = {node_id: [] for node_id in self.nodes}
        for edge, edge_origin in zip(self.edges, self.edge_origins, strict=True):
            source_id = edge["source"]
            target_id = edge["target"]
            label = edge["relation"]
            if self.nodes[source_id].get("query_scope") != self.nodes[target_id].get("query_scope"):
                raise GraphValidationError("Graph edges cannot cross different query scopes")
            self.neighbor_names[source_id].append(f"{label}: {self.nodes[target_id]['name']}")
            self._outgoing_edges[source_id].append((label, target_id))
            self._incoming_edges[target_id].append((label, source_id))
            relation_path = f"{edge_origin.graph_id}:{source_id}-[{label}]->{target_id}"
            self.relation_paths[source_id].append(relation_path)
            self.relation_paths[target_id].append(relation_path)
        self.node_tokens: dict[str, set[str]] = {}
        self.node_namespaces: dict[str, set[str]] = {}
        self._phrase_index: dict[str, list[tuple[int, str, str, str]]] = {}
        self._symbol_index: dict[str, list[tuple[int, str, str, str]]] = {}
        for node_id, node in self.nodes.items():
            haystack = " ".join(
                [
                    node.get("name", ""),
                    node.get("kind", ""),
                    node.get("description", ""),
                    " ".join(node.get("aliases", [])),
                    " ".join(node.get("labels_fr", [])),
                    " ".join(node.get("aliases_fr", [])),
                ]
            )
            self.node_tokens[node_id] = set(tokenize(haystack))
            explicit_ns = node.get("namespaces")
            inferred_ns = set(infer_namespaces(_node_as_doc(node_id, node)))
            if explicit_ns:
                inferred_ns.update(explicit_ns)
            self.node_namespaces[node_id] = inferred_ns

            priority = self.node_origins[node_id].priority
            surface_forms: list[tuple[str, str]] = [(str(node.get("name", "")), "name")]
            surface_forms.extend((str(val), "alias") for val in node.get("aliases", []))
            surface_forms.extend((str(val), "label_fr") for val in node.get("labels_fr", []))
            surface_forms.extend((str(val), "alias_fr") for val in node.get("aliases_fr", []))
            seen_local: set[tuple[str, str]] = set()
            for raw_label, match_kind in surface_forms:
                cleaned = raw_label.strip()
                if not cleaned:
                    continue
                if cleaned in _CASE_SENSITIVE_ELEMENT_SYMBOLS:
                    sym_key = (cleaned, node_id)
                    if sym_key not in seen_local:
                        seen_local.add(sym_key)
                        self._symbol_index.setdefault(cleaned, []).append(
                            (priority, node_id, match_kind, cleaned)
                        )
                    continue
                norm = _normalize_phrase(cleaned)
                if not norm:
                    continue
                local_key = (norm, match_kind)
                if local_key in seen_local:
                    continue
                seen_local.add(local_key)
                self._phrase_index.setdefault(norm, []).append(
                    (priority, node_id, match_kind, cleaned)
                )
        for entries in self._phrase_index.values():
            entries.sort(key=lambda item: (-item[0], item[2] != "name", item[1]))
        for entries in self._symbol_index.values():
            entries.sort(key=lambda item: (-item[0], item[1]))

    def catalog(self) -> tuple[dict[str, Any], ...]:
        """Return the canonical registry records plus runtime composition counts."""

        rows: list[dict[str, Any]] = []
        for spec in self.graph_specs:
            record = spec.as_record()
            # Preserve the existing diagnostic field names while exposing the
            # canonical ``checksum`` and ``merge_priority`` fields alongside
            # them. Documentation consumers can migrate without ambiguity.
            record.update(
                {
                    "sha256": spec.checksum,
                    "priority": spec.merge_priority,
                    "node_count": sum(
                        origin.graph_id == spec.graph_id
                        for origin in self.node_origins.values()
                    ),
                    "edge_count": sum(
                        origin.graph_id == spec.graph_id
                        for origin in self.edge_origins
                    ),
                }
            )
            rows.append(record)
        return tuple(rows)

    def registry_catalog(self) -> dict[str, Any]:
        """Return the graph registry snapshot bound to this runtime instance."""

        return self.graph_registry.catalog()

    def lookup_names(self, names: Iterable[str], *, scope_query: str | None = None) -> list[GraphHit]:
        """Resolve exact concept names or aliases without semantic overreach.

        This is used for governed cross-store joins where a broad token search
        could silently replace a mapped attribute with a related but materially
        different laboratory measurement.
        """

        requested_raw = [str(name).strip() for name in names if str(name).strip()]
        if not requested_raw:
            return []
        requested_casefold = {name.casefold() for name in requested_raw}
        requested_norm = {_normalize_phrase(name) for name in requested_raw if _normalize_phrase(name)}
        matched: list[tuple[int, str]] = []
        for node_id, node in self.nodes.items():
            raw_labels = [
                str(node.get("name") or "").strip(),
                *(str(alias).strip() for alias in node.get("aliases", []) if str(alias).strip()),
                *(str(lbl).strip() for lbl in node.get("labels_fr", []) if str(lbl).strip()),
                *(str(alias).strip() for alias in node.get("aliases_fr", []) if str(alias).strip()),
            ]
            labels_casefold = {lbl.casefold() for lbl in raw_labels if lbl}
            labels_norm = {_normalize_phrase(lbl) for lbl in raw_labels if _normalize_phrase(lbl)}
            if not (requested_casefold.intersection(labels_casefold) or requested_norm.intersection(labels_norm)):
                continue
            if not any(_scope_matches(node, scope_query if scope_query is not None else name) for name in requested_raw):
                continue
            matched.append((-self.node_origins[node_id].priority, node_id))
        matched.sort()
        return [self._hit(node_id) for _, node_id in matched]

    def expand_query(
        self,
        query: str,
        *,
        field_terms: Sequence[str] = (),
        max_terms: int = 8,
        namespaces: Iterable[str] | None = None,
        scope_query: str | None = None,
    ) -> QueryExpansion:
        """Deterministically link query and field terms to governed KG concepts.

        Matches exact phrases and unambiguous domain tokens (English & French)
        prioritizing higher-priority curated graphs, then traverses 1-hop typed
        edges under a strict term budget and conservative weights in [0.25, 0.45]
        so original user query terms always dominate retrieval scoring.
        """

        query_text = str(query or "").strip()
        effective_scope = scope_query if scope_query is not None else query_text
        query_norm_tokens = _PHRASE_TOKEN_RE.findall(_fold_accents(query_text).casefold())
        query_norm_full = " ".join(query_norm_tokens)
        query_token_set = set(query_norm_tokens)
        raw_tokens = _RAW_TOKEN_RE.findall(query_text)
        route_namespaces = {str(ns).strip().casefold() for ns in (namespaces or ()) if str(ns).strip()}

        # Track matched nodes: node_id -> metadata dict.
        matches: dict[str, dict[str, Any]] = {}
        matched_term_list: list[str] = []
        seen_matched_terms: set[str] = set()

        def _record_match(
            node_id: str,
            surface_term: str,
            *,
            match_kind: str,
            source: str,
            phrase_len: int,
        ) -> None:
            node = self.nodes[node_id]
            if not _scope_matches(node, effective_scope):
                return
            origin = self.node_origins[node_id]
            existing = matches.get(node_id)
            if existing is None:
                matches[node_id] = {
                    "node_id": node_id,
                    "priority": origin.priority,
                    "phrase_len": phrase_len,
                    "match_kind": match_kind,
                    "surface": surface_term,
                    "sources": {source},
                    "is_name": match_kind == "name",
                }
            else:
                existing["sources"].add(source)
                if phrase_len > existing["phrase_len"]:
                    existing["phrase_len"] = phrase_len
                    existing["surface"] = surface_term
                    existing["match_kind"] = match_kind
                    existing["is_name"] = match_kind == "name"
            term_key = surface_term.casefold()
            if term_key not in seen_matched_terms:
                seen_matched_terms.add(term_key)
                matched_term_list.append(surface_term)

        # 1. Longest-phrase-first matching on query n-grams.
        covered_positions: set[int] = set()
        n_tokens = len(query_norm_tokens)
        for length in range(min(_MAX_PHRASE_NGRAM, n_tokens), 0, -1):
            for start in range(0, n_tokens - length + 1):
                span = set(range(start, start + length))
                if span.issubset(covered_positions):
                    continue
                phrase = " ".join(query_norm_tokens[start : start + length])
                if length == 1:
                    if phrase in _GENERIC_UNIGRAM_BLOCKLIST:
                        continue
                    if len(phrase) <= 2 and phrase not in _EXACT_SHORT_AGRONOMY_TOKENS:
                        continue
                candidates = self._phrase_index.get(phrase)
                if not candidates:
                    continue
                best_priority = candidates[0][0]
                matched_any = False
                for prio, node_id, match_kind, raw_label in candidates:
                    if prio < best_priority:
                        break
                    node = self.nodes[node_id]
                    if not _scope_matches(node, effective_scope):
                        continue
                    _record_match(
                        node_id,
                        raw_label,
                        match_kind=match_kind,
                        source="query",
                        phrase_len=length,
                    )
                    matched_any = True
                if matched_any and length >= 2:
                    covered_positions.update(span)

        # 2. Case-sensitive standalone chemical symbols (e.g., "N", "P", "K", "S", "Zn").
        for raw_tok in raw_tokens:
            if raw_tok in _CASE_SENSITIVE_ELEMENT_SYMBOLS:
                candidates = self._symbol_index.get(raw_tok)
                if not candidates:
                    continue
                best_priority = candidates[0][0]
                for prio, node_id, match_kind, raw_label in candidates:
                    if prio < best_priority:
                        break
                    _record_match(
                        node_id,
                        raw_label,
                        match_kind=match_kind,
                        source="query",
                        phrase_len=1,
                    )

        # 3. Exact matching for governed field_terms (e.g., Prairie DSS bridge attributes).
        for raw_field_term in field_terms:
            cleaned = str(raw_field_term or "").strip()
            if not cleaned:
                continue
            norm = _normalize_phrase(cleaned)
            if not norm:
                continue
            candidates = self._phrase_index.get(norm)
            if not candidates:
                continue
            best_priority = candidates[0][0]
            for prio, node_id, match_kind, raw_label in candidates:
                if prio < best_priority:
                    break
                _record_match(
                    node_id,
                    raw_label,
                    match_kind=match_kind,
                    source="field_term",
                    phrase_len=len(norm.split()),
                )

        # Deduplicate matched nodes by canonical concept name (higher priority wins).
        ordered_matches = sorted(
            matches.values(),
            key=lambda item: (
                "query" not in item["sources"],
                -item["priority"],
                -item["phrase_len"],
                item["node_id"],
            ),
        )
        deduped_matches: list[dict[str, Any]] = []
        seen_canonical_names: set[str] = set()
        for item in ordered_matches:
            canon_key = _normalize_phrase(self.nodes[item["node_id"]].get("name", ""))
            if canon_key in seen_canonical_names:
                continue
            seen_canonical_names.add(canon_key)
            deduped_matches.append(item)

        matched_node_ids = tuple(item["node_id"] for item in deduped_matches)

        # Determine if non-crop domain concepts matched so generic crop disease lists do not flood expansion.
        has_specific_non_crop = any(
            str(self.nodes[item["node_id"]].get("kind", "")).casefold() != "crop"
            and "query" in item["sources"]
            for item in deduped_matches
        )

        # 4. Collect candidate expansion terms with conservative weights in [0.25, 0.45].
        candidate_weights: dict[str, tuple[float, str]] = {}

        def _is_already_in_query(term: str) -> bool:
            norm = _normalize_phrase(term)
            if not norm:
                return True
            if norm in query_norm_full.split():
                return True
            if f" {norm} " in f" {query_norm_full} ":
                return True
            return False

        def _propose_term(term: str, weight: float, *, allow_existing_tokens: bool = False) -> None:
            cleaned = " ".join(str(term).split()).strip()
            norm = _normalize_phrase(cleaned)
            if not cleaned or not norm:
                return
            words = norm.split()
            if len(words) > 5:
                return
            if len(words) == 1 and (
                norm in _GENERIC_UNIGRAM_BLOCKLIST
                or (len(norm) <= 2 and norm not in _EXACT_SHORT_AGRONOMY_TOKENS)
            ):
                return
            if norm in _GENERIC_EXPANSION_TARGETS:
                return
            if not allow_existing_tokens and _is_already_in_query(cleaned):
                return
            clamped = round(min(0.45, max(0.25, float(weight))), 4)
            prev = candidate_weights.get(norm)
            if prev is None or clamped > prev[0]:
                candidate_weights[norm] = (clamped, cleaned)

        for item in deduped_matches:
            node_id = item["node_id"]
            node = self.nodes[node_id]
            origin = self.node_origins[node_id]
            node_name = str(node.get("name", "")).strip()
            node_kind = str(node.get("kind", "")).casefold()
            from_query = "query" in item["sources"]
            source_factor = 1.0 if from_query else 0.90

            # 4a. Canonical concept name when matched via symptom, alias, French label, or field_term.
            if not item["is_name"] or not from_query:
                _propose_term(node_name, 0.45 * source_factor)

            # 4b. Concise, high-signal English aliases from curated seed or SoilWise.
            is_crop = node_kind == "crop"
            skip_crop_synonyms = is_crop and has_specific_non_crop and item["is_name"]
            alias_budget = 0 if skip_crop_synonyms else (2 if origin.priority >= 100 else 1)
            added_aliases = 0
            for alias in node.get("aliases", []):
                if added_aliases >= alias_budget:
                    break
                alias_str = str(alias).strip()
                alias_norm = _normalize_phrase(alias_str)
                if not alias_norm or alias_str in _CASE_SENSITIVE_ELEMENT_SYMBOLS:
                    continue
                if len(alias_norm.split()) > 3:
                    continue
                if _is_already_in_query(alias_str):
                    continue
                if alias_norm == _normalize_phrase(node_name):
                    continue
                _propose_term(alias_str, 0.37 * source_factor)
                added_aliases += 1

            # 4c. 1-hop typed edge traversal.
            for relation, target_id in self._outgoing_edges.get(node_id, ()):
                rel_weight = _EXPANSION_RELATION_WEIGHTS.get(relation)
                if rel_weight is None:
                    continue
                if is_crop and has_specific_non_crop and relation in {
                    "can_be_affected_by",
                    "requires_fertility_planning_for",
                    "managed_by",
                    "requires",
                    "related_to",
                }:
                    continue
                target_node = self.nodes.get(target_id)
                if target_node is None or not _scope_matches(target_node, effective_scope):
                    continue
                target_ns = self.node_namespaces.get(target_id, set())
                ns_bonus = 0.02 if (route_namespaces and route_namespaces.intersection(target_ns)) else 0.0
                prio_bonus = 0.02 if origin.priority >= 100 else -0.02
                _propose_term(
                    str(target_node.get("name", "")),
                    (rel_weight + ns_bonus + prio_bonus) * source_factor,
                )

            # Also check reverse high-signal measurement/diagnostic edges (excluding generic managed_by).
            if not (is_crop and has_specific_non_crop):
                for relation, source_id in self._incoming_edges.get(node_id, ()):
                    if relation not in {"indicates", "measures", "measured_by", "narrower"}:
                        continue
                    source_node = self.nodes.get(source_id)
                    if source_node is None or not _scope_matches(source_node, effective_scope):
                        continue
                    if str(source_node.get("kind", "")).casefold() == "crop" and has_specific_non_crop:
                        continue
                    _propose_term(
                        str(source_node.get("name", "")),
                        (_EXPANSION_RELATION_WEIGHTS.get(relation, 0.28) - 0.04) * source_factor,
                    )

        # Rank expansion terms deterministically and apply max_terms budget.
        budget = max(0, int(max_terms))
        ranked_terms = sorted(
            candidate_weights.values(),
            key=lambda pair: (-pair[0], len(pair[1].split()), pair[1].casefold()),
        )[:budget]
        expansion_terms = tuple(term for _, term in ranked_terms)
        term_weights = {term: weight for weight, term in ranked_terms}

        # 5. Build substantive bridge_hints (never bare description==name stubs).
        bridge_hints: list[dict[str, Any]] = []
        for item in deduped_matches:
            node_id = item["node_id"]
            node = self.nodes[node_id]
            origin = self.node_origins[node_id]
            name = str(node.get("name", "")).strip()
            description = str(node.get("description", "")).strip()
            outgoing = self._outgoing_edges.get(node_id, ())
            has_substantive_desc = _node_has_substantive_description(name, description)
            has_curated_edges = origin.priority >= 100 and bool(outgoing)
            if not (has_substantive_desc or has_curated_edges):
                continue
            rel_strings = [
                f"{rel}: {self.nodes[target_id]['name']}"
                for rel, target_id in outgoing
                if target_id in self.nodes and _normalize_phrase(self.nodes[target_id]["name"]) not in _GENERIC_EXPANSION_TARGETS
            ][:4]
            sources_set = item["sources"]
            matched_from = "both" if len(sources_set) > 1 else next(iter(sources_set))
            bridge_hints.append(
                {
                    "node_id": node_id,
                    "name": name,
                    "kind": str(node.get("kind", "")),
                    "description": description,
                    "graph_id": origin.graph_id,
                    "authority_role": origin.authority_role,
                    "relations": rel_strings,
                    "matched_from": matched_from,
                }
            )

        return QueryExpansion(
            matched_nodes=matched_node_ids,
            matched_terms=tuple(matched_term_list),
            expansion_terms=expansion_terms,
            term_weights=term_weights,
            bridge_hints=tuple(bridge_hints),
        )

    def search(
        self,
        query: str,
        limit: int = 5,
        namespaces: Iterable[str] | None = None,
        query_expansion: Iterable[str] | None = None,
        *,
        scope_query: str | None = None,
    ) -> list[GraphHit]:
        q_tokens = set(tokenize(query)) - GRAPH_QUERY_STOPWORDS
        expansion_tokens = set(tokenize(" ".join(query_expansion or []))) - GRAPH_QUERY_STOPWORDS
        query_nutrients = q_tokens & NUTRIENT_TOKENS
        query_crops = q_tokens & CROP_TOKENS
        route_namespaces = set(namespaces or [])
        hits: list[tuple[float, str]] = []
        for node_id in self.nodes:
            if not _scope_matches(self.nodes[node_id], scope_query if scope_query is not None else query):
                continue
            hay_tokens = self.node_tokens.get(node_id, set())
            overlap = q_tokens & hay_tokens
            expansion_overlap = expansion_tokens & hay_tokens
            if overlap or expansion_overlap:
                score = float(len(overlap)) + (0.35 * len(expansion_overlap))
                if query_nutrients and not query_nutrients & hay_tokens:
                    score *= 0.45
                if "sulfur" in query_nutrients and {"dioxide", "acid"} & hay_tokens and not (
                    {"dioxide", "acid"} & q_tokens
                ):
                    score *= 0.3
                node_crops = hay_tokens & CROP_TOKENS
                if query_crops and node_crops and query_crops.isdisjoint(node_crops):
                    score *= 0.35
                node_namespaces = self.node_namespaces.get(node_id, set())
                if route_namespaces:
                    namespace_overlap = len(route_namespaces & node_namespaces)
                    if namespace_overlap:
                        score *= 1.0 + min(0.5, 0.2 * namespace_overlap)
                    else:
                        score *= 0.72
                hits.append((score, node_id))
        hits.sort(reverse=True)
        return [self._hit(node_id) for _, node_id in hits[:limit]]

    def _hit(self, node_id: str) -> GraphHit:
        node = self.nodes[node_id]
        origin = self.node_origins[node_id]
        return GraphHit(
            node_id=node_id,
            name=node["name"],
            kind=node.get("kind", ""),
            evidence=node.get("description", ""),
            neighbors=tuple(self.neighbor_names.get(node_id, [])[:4]),
            namespaces=tuple(sorted(self.node_namespaces.get(node_id, set()))),
            graph_id=origin.graph_id,
            graph_version=origin.version,
            graph_source=origin.source,
            graph_license=origin.license,
            graph_sha256=origin.sha256,
            authority_role=origin.authority_role,
            relation_paths=tuple(self.relation_paths.get(node_id, [])[:4]),
        )


def _scope_matches(node: dict[str, Any], query: str) -> bool:
    # Scope uses the literal question, never planner expansion tokens.
    tokens = set(tokenize(query))
    return all(any(set(tokenize(term)).issubset(tokens) for term in group)
               for group in node.get("query_scope", []))


def _load_graph(manifest: GraphManifest) -> _LoadedGraphArtifact:
    payload = _read_json_object(manifest.data_path, kind="knowledge graph")
    raw_nodes = payload.get("nodes")
    raw_edges = payload.get("edges", [])
    if not isinstance(raw_nodes, list):
        raise GraphValidationError(f"knowledge graph nodes must be an array in {manifest.data_path}")
    if not isinstance(raw_edges, list):
        raise GraphValidationError(f"knowledge graph edges must be an array in {manifest.data_path}")

    nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    for index, raw_node in enumerate(raw_nodes):
        location = f"{manifest.data_path} node[{index}]"
        if not isinstance(raw_node, dict):
            raise GraphValidationError(f"{location} must be an object")
        node_id = _required_string(raw_node, "id", location)
        if node_id in node_ids:
            raise GraphValidationError(
                f"duplicate node id {node_id!r} within graph {manifest.graph_id!r}"
            )
        node_ids.add(node_id)
        _required_string(raw_node, "name", location)
        _required_string(raw_node, "kind", location)
        for key in ("description", "source", "license"):
            if key in raw_node and not isinstance(raw_node[key], str):
                raise GraphValidationError(f"{location}.{key} must be a string")
        if "query_scope" in raw_node:
            scope = raw_node["query_scope"]
            if (not isinstance(scope, list) or not scope or
                any(not isinstance(group, list) or not group or
                    any(not isinstance(term, str) or not tokenize(term) for term in group)
                    for group in scope)):
                raise GraphValidationError(f"{location}.query_scope must be nonempty groups of terms")
        aliases = raw_node.get("aliases", [])
        if not isinstance(aliases, list) or any(not isinstance(value, str) for value in aliases):
            raise GraphValidationError(f"{location}.aliases must be an array of strings")
        for lang_field in ("labels_fr", "aliases_fr"):
            if lang_field in raw_node:
                lang_vals = raw_node[lang_field]
                if not isinstance(lang_vals, list) or any(not isinstance(value, str) for value in lang_vals):
                    raise GraphValidationError(f"{location}.{lang_field} must be an array of strings")
        if "external_links" in raw_node:
            ext_links = raw_node["external_links"]
            if not isinstance(ext_links, list) or any(
                not isinstance(entry, dict)
                or not isinstance(entry.get("vocab"), str)
                or not entry.get("vocab", "").strip()
                or not isinstance(entry.get("id"), str)
                or not entry.get("id", "").strip()
                or not isinstance(entry.get("uri"), str)
                or not entry.get("uri", "").strip()
                for entry in ext_links
            ):
                raise GraphValidationError(
                    f"{location}.external_links must be an array of objects with vocab, id, and uri strings"
                )
        explicit_namespaces = raw_node.get("namespaces")
        if explicit_namespaces is not None:
            if not isinstance(explicit_namespaces, list) or any(
                not isinstance(value, str) or not _NAMESPACE_RE.fullmatch(value)
                for value in explicit_namespaces
            ):
                raise GraphValidationError(f"{location}.namespaces must contain valid namespace identifiers")
            if manifest.manifest_declared and not set(explicit_namespaces).issubset(manifest.namespaces):
                undeclared = sorted(set(explicit_namespaces) - set(manifest.namespaces))
                raise GraphValidationError(
                    f"{location} uses namespaces absent from manifest {manifest.graph_id!r}: {undeclared}"
                )
        nodes.append(dict(raw_node))

    edges: list[dict[str, str]] = []
    for index, raw_edge in enumerate(raw_edges):
        location = f"{manifest.data_path} edge[{index}]"
        if not isinstance(raw_edge, dict):
            raise GraphValidationError(f"{location} must be an object")
        source = _required_string(raw_edge, "source", location)
        target = _required_string(raw_edge, "target", location)
        relation = _required_string(raw_edge, "relation", location)
        if not _RELATION_RE.fullmatch(relation):
            raise GraphValidationError(f"invalid relation {relation!r} at {location}")
        if manifest.relation_vocabulary and relation not in manifest.relation_vocabulary:
            raise GraphValidationError(
                f"relation {relation!r} at {location} is absent from manifest relation_vocabulary"
            )
        edges.append({"source": source, "target": target, "relation": relation})
    return _LoadedGraphArtifact(
        manifest=manifest,
        nodes=tuple(nodes),
        edges=tuple(edges),
    )


def _manifest_sidecar(data_path: Path) -> Path:
    return data_path.with_name(f"{data_path.stem}.manifest.json")


def _read_json_object(path: Path, *, kind: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise GraphValidationError(f"{kind} does not exist: {path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GraphValidationError(f"unable to read {kind} {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise GraphValidationError(f"{kind} must be a JSON object: {path}")
    return payload


def _required_string(payload: dict[str, Any], key: str, location: Path | str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise GraphValidationError(f"{location}.{key} must be a non-empty string")
    return value.strip()


def _required_string_list(
    payload: dict[str, Any],
    key: str,
    location: Path | str,
    *,
    pattern: re.Pattern[str],
) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or not value:
        raise GraphValidationError(f"{location}.{key} must be a non-empty array")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise GraphValidationError(f"invalid {key} value {item!r} in {location}")
        if item in normalized:
            raise GraphValidationError(f"duplicate {key} value {item!r} in {location}")
        normalized.append(item)
    return tuple(normalized)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _node_as_doc(node_id: str, node: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": node_id,
        "title": node.get("name", ""),
        "text": node.get("description", ""),
        "tags": [node.get("kind", ""), *node.get("aliases", [])],
    }
