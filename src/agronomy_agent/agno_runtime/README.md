# Agno runtime adapters

## Purpose and status

This package implements local retrieval, knowledge graphs, and capability adapters under the `agno` runtime name. The active implementation does not call the Agno SDK; its optional presence and version are reported as metadata only. Local runtime retrieval currently uses a pure-Python BM25 inverted index (`local_index.py`) plus deterministic token-coverage and topic-focus reranking (`knowledge_factory.py`), not dense vector embeddings or LLM-driven search. Fields such as `search_type: hybrid`, `embedder_profile`, `contents_table`, and `vector_table` in `configs/rag.yaml` are reserved profile/trace metadata rather than active vector-search wiring. `resolve_agent_runtime` currently accepts only `agno`. The adapters do not make every registered capability part of the live chat path; execution and evidence integration must be verified end to end.

## Entry points

- `runtime.py` resolves the active runtime.
- `local_index.py` supplies the local lexical index and `RetrievedDoc` records.
- `knowledge_factory.py` builds the local Agno knowledge facade.
- `knowledge_graph.py` loads/searches configured graph JSON.
- `tool_adapters.py` exposes capability executors to Agno-facing code.
- `source_ingest.py` is the explicit network-backed source ingestion CLI implementation.

Model generation and production traces are owned by `agent.py`,
`execution_core.py`, and the server execution path. Historical Agno comparison,
model, trace, and promotion adapters were removed because they had no live
consumer or tests.

## Inputs and outputs

Inputs are versioned RAG/model configuration plus admitted corpus, graph, and source manifests. Outputs are retrieval hits, graph hits, capability results, model messages, and trace projections. Every result should retain the identity needed to reconnect it to its source artifact or invocation.

## Invariants

- Runtime selection is explicit; removed runtimes do not revive through fallback.
- Corpus policy is applied before indexing. Presence on disk is not admission.
- `retriever_adapter.py::route_to_knowledge_filters` filters retrieval to `retrieval_policy` values `["standard", "context_only"]`, matching `agent.py::_filter_docs_by_retrieval_policy` (which rejects other policies as `unsupported_retrieval_policy`). Rows tagged `retrieval_policy: "decisive"` (such as `project_decisive-0001.jsonl`) therefore remain excluded at retrieval time unless both the adapter filter and downstream policy gate are updated together.
- Graph output is vocabulary/relationship context, not field truth or action authority.
- Model adapters receive bounded evidence and do not own corpus or safety policy.
- Tool adapters expose an executor; they do not by themselves prove planner, verifier, renderer, and persistence parity.

## Add a graph

The loader accepts multiple paths under `retrieval.graph_paths`; governed runtime profiles set `require_graph_manifests: true`. The extension contract is:

1. create the graph JSON under an admitted `data/` location;
2. add a graph manifest declaring stable graph ID/version, schema, source and licence, checksum, namespace ownership, priority, collision policy, and authority role;
3. validate node IDs, required fields, relations, dangling edges, and cross-graph collisions;
4. add the path/manifest to the active RAG configuration;
5. add exact-name, routed search, provenance, collision, and missing-file tests; and
6. update the generated graph catalog/public docs only after validation.

Current graph JSON uses `nodes` and `edges`; node records require at least `id` and `name`, while edges use `source`, `target`, and an optional `relation`. Governed composition verifies the manifest/schema/checksum, declared namespaces and relation vocabulary, duplicate graph and node identities, collision precedence, and dangling edges before use. Manifest-free loading remains only as a non-authoritative compatibility path for direct callers and fixtures.

Nodes may declare `query_scope` as a nonempty list of nonempty term groups.
Every group must match at least one term in the literal query; a term matches
when all its normalized tokens occur. Planner expansion cannot satisfy this
scope. Focused searches and mapped-name joins pass the original user question
as `scope_query`. Direct callers that omit it use their literal search query or
requested name; a short alias alone may not retrieve a scoped node. Edges between different
scopes are rejected to prevent out-of-scope neighbors from leaking into hints.
Scope is a lexical retrieval restriction, not proof of relevance or authority.

## Add a retriever or model backend

Implement the shared backend contract, preserve stable result fields, inject it during resource composition, and run parity tests against the default local implementation. Do not branch behavior throughout `agent.py` or chat services based on concrete backend classes.

## Configuration

The active governed profile is `configs/rag.yaml`, admitted
by `configs/runtime_profiles.json`. Frozen and candidate profiles are not
selectable by file presence. The public v1/final-MVP files are historical
benchmark identity inputs and may point to intentionally absent legacy payloads.
Relative configured artifacts resolve through repository/config artifact roots
and must be included in identity hashing.

Compiled lexical indexes are disposable cache state. Each directory defaults
to eight retained entries and 256 MiB of logical bytes, controlled by
`AGRONOMY_AGENT_AGNO_INDEX_CACHE_MAX_ENTRIES` and
`AGRONOMY_AGENT_AGNO_INDEX_CACHE_MAX_BYTES`. The byte limit still applies when
the entry limit is disabled; zero bytes disables persistence. Cache writes
preserve a 1 GiB free-space reserve by default, configured by
`AGRONOMY_AGENT_AGNO_INDEX_CACHE_MIN_FREE_BYTES`. A refused write leaves
retrieval available in memory. Writers use separate staging files; pruning is
best effort across processes. Keep this directory private and separate from
user or source records.

## Validation

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q \
  tests/test_retrieval.py \
  tests/test_query_context.py \
  tests/test_public_tool_adapters.py
```

Add a startup/preflight test for every new graph or backend. A search-unit test alone does not prove live chat or evidence use.

## Failure modes

Missing/corrupt artifacts, graph collisions, dangling edges, policy exclusion, stale cache identity, unsupported runtime, and incompatible backend output must be explicit. Network-backed ingestion never gains egress merely because an adapter exists.
