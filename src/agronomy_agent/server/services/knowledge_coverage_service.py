"""Lightweight inventory of installed offline corpora and knowledge graphs."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import yaml

from agronomy_agent.paths import repo_path

SCHEMA_VERSION = "open_agronomy_agent.knowledge_coverage.v2"
DEFAULT_RAG_CONFIG_PATH = Path("configs/rag.yaml")
DEFAULT_CORPUS_POLICY_PATH = Path("data/manifests/runtime_corpus_policy.json")

_CORPUS_METADATA: dict[str, tuple[str, str]] = {
    "canadian_context": ("Canadian agronomic context & extension", "Canada"),
    "canadian_live": ("Canadian regulatory & live-authority references", "Canada"),
    "project_context": ("Agronomic methods & general context", "General"),
    "project_decisive": ("Safety & decision-boundary policies", "General"),
    "soilwise_context": ("SoilWise open soil ontology & glossary", "International"),
    "foundations": ("Agronomy science foundations", "General"),
    "us-nrcs-full-reference": ("USDA NRCS ecological site reference", "United States"),
}

_GRAPH_LABELS: dict[str, str] = {
    "agronomy_knowledge_graph": "Agronomy concepts graph",
    "soilwise_knowledge_graph": "SoilWise soil science graph",
}

_STAT_CACHE: dict[tuple[str, int, int], Any] = {}


def _resolve_repo_file(path: str | Path) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else repo_path(str(candidate))


def _load_json_cached(path: Path) -> Any:
    stat = path.stat()
    key = (f"json:{path}", stat.st_mtime_ns, stat.st_size)
    if key not in _STAT_CACHE:
        _STAT_CACHE[key] = json.loads(path.read_text(encoding="utf-8"))
    return _STAT_CACHE[key]


def _count_jsonl_rows_cached(path: Path) -> int:
    stat = path.stat()
    key = (f"jsonl:{path}", stat.st_mtime_ns, stat.st_size)
    if key not in _STAT_CACHE:
        with path.open("r", encoding="utf-8") as handle:
            _STAT_CACHE[key] = sum(1 for line in handle if line.strip())
    return int(_STAT_CACHE[key])


def _normalize_shard_id(path_str: str) -> str:
    stem = Path(path_str).stem
    if "-" in stem and stem.rsplit("-", 1)[1].isdigit():
        return stem.rsplit("-", 1)[0]
    return stem


def _infer_jurisdiction(corpus_id: str, evidence_tier: str) -> str:
    if corpus_id in _CORPUS_METADATA:
        return _CORPUS_METADATA[corpus_id][1]
    tier = evidence_tier.lower()
    if "canadian" in tier or "canada" in corpus_id.lower():
        return "Canada"
    if "us_" in tier or "nrcs" in corpus_id.lower():
        return "United States"
    if "ontology" in tier:
        return "International"
    return "General"


def _human_label(corpus_id: str) -> str:
    if corpus_id in _CORPUS_METADATA:
        return _CORPUS_METADATA[corpus_id][0]
    return corpus_id.replace("_", " ").replace("-", " ").strip().capitalize()


def _index_store_manifests(rag_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map repo-relative shard paths to row counts from configured store manifests."""
    shard_rows: dict[str, dict[str, Any]] = {}
    release_profile = rag_config.get("release_profile")
    if not isinstance(release_profile, dict):
        return shard_rows
    for key in ("active_store", "production_foundations_store"):
        manifest_rel = release_profile.get(key)
        if not isinstance(manifest_rel, str) or not manifest_rel.strip():
            continue
        manifest_path = _resolve_repo_file(manifest_rel)
        if not manifest_path.is_file():
            continue
        try:
            manifest = _load_json_cached(manifest_path)
        except (OSError, ValueError):
            continue
        base_rel = Path(manifest_rel).parent
        for shard in manifest.get("shards") or []:
            if not isinstance(shard, dict) or not isinstance(shard.get("path"), str):
                continue
            full_rel = (base_rel / shard["path"]).as_posix()
            shard_rows[full_rel] = shard
    return shard_rows


def _load_policy_by_path(policy_path: Path) -> dict[str, dict[str, Any]]:
    if not policy_path.is_file():
        return {}
    try:
        payload = _load_json_cached(policy_path)
    except (OSError, ValueError):
        return {}
    entries = payload.get("corpora") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return {}
    return {
        str(entry["path"]): entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    }


def _graph_summary(path_str: str) -> dict[str, Any]:
    graph_path = _resolve_repo_file(path_str)
    graph_id = Path(path_str).stem
    label = _GRAPH_LABELS.get(graph_id, graph_id.replace("_", " ").capitalize())
    if not graph_path.is_file():
        return {
            "id": graph_id,
            "label": label,
            "path": path_str,
            "node_count": 0,
            "edge_count": 0,
            "status": "missing",
        }
    try:
        payload = _load_json_cached(graph_path)
        nodes = payload.get("nodes") if isinstance(payload, dict) else None
        edges = payload.get("edges") if isinstance(payload, dict) else None
        node_count = len(nodes) if isinstance(nodes, list) else 0
        edge_count = len(edges) if isinstance(edges, list) else 0
        return {
            "id": graph_id,
            "label": label,
            "path": path_str,
            "node_count": node_count,
            "edge_count": edge_count,
            "status": "ready" if node_count > 0 else "empty",
        }
    except (OSError, ValueError):
        return {
            "id": graph_id,
            "label": label,
            "path": path_str,
            "node_count": 0,
            "edge_count": 0,
            "status": "unavailable",
        }


def canadian_knowledge_coverage(
    *,
    rag_config_path: Path | None = None,
    corpus_policy_path: Path | None = None,
) -> dict[str, Any]:
    """Return a fast, accurate inventory of installed offline corpora and graphs."""
    config_file = _resolve_repo_file(rag_config_path or DEFAULT_RAG_CONFIG_PATH)
    rag_config: dict[str, Any] = {}
    if config_file.is_file():
        try:
            loaded = yaml.safe_load(config_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rag_config = loaded
        except (OSError, yaml.YAMLError):
            rag_config = {}

    retrieval = rag_config.get("retrieval") if isinstance(rag_config.get("retrieval"), dict) else {}
    release_profile = rag_config.get("release_profile") if isinstance(rag_config.get("release_profile"), dict) else {}
    store_id = str(release_profile.get("profile_id") or "offline-agronomy")

    configured_policy = retrieval.get("corpus_policy_manifest")
    resolved_policy_path = _resolve_repo_file(
        corpus_policy_path or (configured_policy if isinstance(configured_policy, str) else DEFAULT_CORPUS_POLICY_PATH)
    )
    policy_by_path = _load_policy_by_path(resolved_policy_path)
    manifest_shards = _index_store_manifests(rag_config)

    corpora: list[dict[str, Any]] = []
    active_documents = 0
    on_demand_documents = 0
    startup_all_ready = True

    corpus_paths = retrieval.get("corpus_paths")
    if isinstance(corpus_paths, list):
        for rel_path in corpus_paths:
            if not isinstance(rel_path, str) or not rel_path.strip():
                continue
            file_path = _resolve_repo_file(rel_path)
            corpus_id = _normalize_shard_id(rel_path)
            policy_entry = policy_by_path.get(rel_path, {})
            manifest_entry = manifest_shards.get(rel_path, {})
            evidence_tier = str(policy_entry.get("evidence_tier") or "project_reference")
            eligibility = str(policy_entry.get("runtime_eligibility") or "context_only")
            if file_path.is_file():
                row_count = int(manifest_entry.get("rows") or _count_jsonl_rows_cached(file_path))
                item_status = "ready"
                active_documents += row_count
            else:
                row_count = 0
                item_status = "missing"
                startup_all_ready = False
            corpora.append(
                {
                    "id": corpus_id,
                    "label": _human_label(corpus_id),
                    "jurisdiction": _infer_jurisdiction(corpus_id, evidence_tier),
                    "row_count": row_count,
                    "status": item_status,
                    "activation": str(policy_entry.get("activation") or "startup"),
                    "evidence_tier": evidence_tier,
                    "runtime_eligibility": eligibility,
                    "path": rel_path,
                }
            )

    on_demand_releases = retrieval.get("on_demand_corpus_releases")
    if isinstance(on_demand_releases, list):
        for release in on_demand_releases:
            if not isinstance(release, dict):
                continue
            release_id = str(release.get("release_id") or "").strip()
            manifest_rel = str(release.get("manifest_path") or "").strip()
            if not release_id or not manifest_rel:
                continue
            manifest_path = _resolve_repo_file(manifest_rel)
            row_count = 0
            shard_count = 0
            item_status = "not_installed"
            if manifest_path.is_file():
                try:
                    manifest = _load_json_cached(manifest_path)
                    row_count = int(manifest.get("rows") or manifest.get("row_count") or 0)
                    shards_dir = manifest_path.parent / "shards"
                    if shards_dir.is_dir():
                        shard_count = sum(1 for item in shards_dir.glob("*.jsonl") if item.is_file())
                    item_status = "ready" if row_count > 0 and shard_count > 0 else "not_installed"
                except (OSError, ValueError):
                    item_status = "unavailable"
            if item_status == "ready":
                on_demand_documents += row_count
            corpora.append(
                {
                    "id": release_id,
                    "label": _human_label(release_id),
                    "jurisdiction": str(release.get("jurisdiction") or _infer_jurisdiction(release_id, "")),
                    "row_count": row_count,
                    "status": item_status,
                    "activation": str(release.get("activation") or "on_demand"),
                    "evidence_tier": "US_government_analogue_reference"
                    if "nrcs" in release_id.lower()
                    else "on_demand_reference",
                    "runtime_eligibility": str(release.get("retrieval_policy") or "context_only"),
                    "path": manifest_rel,
                    "shard_count": shard_count,
                }
            )

    graph_paths = retrieval.get("graph_paths")
    knowledge_graphs = [
        _graph_summary(path_str)
        for path_str in (graph_paths if isinstance(graph_paths, list) else [])
        if isinstance(path_str, str) and path_str.strip()
    ]

    ready_corpora = sum(1 for item in corpora if item["status"] == "ready")
    ready_graphs = sum(1 for item in knowledge_graphs if item["status"] == "ready")
    total_documents = active_documents + on_demand_documents
    total_graph_nodes = sum(int(item["node_count"]) for item in knowledge_graphs)
    total_graph_edges = sum(int(item["edge_count"]) for item in knowledge_graphs)

    if not corpora and not knowledge_graphs:
        overall_status = "unavailable"
    elif startup_all_ready and ready_graphs == len(knowledge_graphs):
        overall_status = "ready"
    elif ready_corpora > 0 or ready_graphs > 0:
        overall_status = "degraded"
    else:
        overall_status = "unavailable"

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
        "store_id": store_id,
        "status": overall_status,
        "available": overall_status != "unavailable",
        "knowledge_coverage_ready": overall_status == "ready",
        "total_documents": total_documents,
        "active_documents": active_documents,
        "on_demand_documents": on_demand_documents,
        "corpora": corpora,
        "knowledge_graphs": knowledge_graphs,
        "summary": {
            "corpus_count": len(corpora),
            "ready_corpus_count": ready_corpora,
            "graph_count": len(knowledge_graphs),
            "ready_graph_count": ready_graphs,
            "active_documents": active_documents,
            "on_demand_documents": on_demand_documents,
            "total_documents": total_documents,
            "total_graph_nodes": total_graph_nodes,
            "total_graph_edges": total_graph_edges,
        },
        "boundary": (
            "Installed local offline reference corpora and knowledge graphs. "
            "Regional guidance and U.S. analogue references do not replace current local labels or field measurements."
        ),
    }
