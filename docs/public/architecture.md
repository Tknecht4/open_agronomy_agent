# Architecture

Open Agronomy Agent is a local-first evidence system. The language model is one component inside a governed pipeline; it is not the authority layer.

## Request path

1. The question frame binds the request to available field identity, crop, jurisdiction, time, management history, polygon geometry, and observations.
2. The router classifies intent, risk, and query shape. Registry-driven planners select retrieval and tool capabilities. Missing context remains explicit rather than being converted to a default value.
3. Corpus policy removes quarantined files before indexing. Upstream knowledge-graph query expansion (`KnowledgeGraph.expand_query`) enriches lexical BM25F + bigram retrieval over the `1,306` admitted startup chunks, producing evidence capsules with source, role, scope, currency, applicability, and limitations.
4. Structured tools add deterministic facts. Network adapters declare online/offline status and cache provenance. The calculator executor accepts typed inputs; a bounded planner may extract only explicit supported arithmetic requests and must not infer an agronomic target.
5. The context packer gives the selected local model a bounded evidence packet and the compact Open Agronomy kernel. The backend manages a private localhost `llama-server` (GGUF) child process on Metal, Vulkan, CUDA, or CPU (or connects to an explicit `AGRONOMY_LLM_BASE_URL` endpoint such as Ollama or LM Studio).
6. Risk-tiered SSE streaming and validation control output delivery: `low` and `medium` risk turns stream tokens live to the browser, while `high` and `regulated` turns hold until answer validation completes. Answer validation checks evidence use, high-consequence boundaries, missing inputs, and required escalation. It may request revision or abstention; it cannot turn weak evidence into strong evidence.
7. The local SQLite trace store preserves the question, exact model input, retrieval/tool records, answer, field linkage, and implementation identity, with full `.zip` workspace backup/restore support.

## Model independence

Model profiles and the local GGUF catalog own generation limits, context windows (discovered dynamically via `/props`), verified optional Gemma 4 MTP drafter weights (`-md` / `--spec-type draft-mtp`), and optional vision-projector (`--mmproj`) capabilities. Evidence governance, tool schemas, answer contracts, and trace schemas are shared across pinned models (such as Gemma 4 E2B and E4B), user drop-in `.gguf` weights, and external OpenAI-compatible servers. Benchmark arms separate raw-model ability, kernel effects, structured field context, and the governed knowledge path so a model upgrade is not confused with a harness upgrade.

## Trust boundary

The system distinguishes:

- **field truth:** grower records, measurements, observations, laboratory results, and verified geometry;
- **decisive guidance:** current, applicable authority that can support an action within stated limits;
- **context:** regional statistics, classifications, historical descriptions, and conceptual relationships;
- **quarantined material:** useful for provenance or research but excluded from model context.

The interface should expose the direct answer first, then evidence, assumptions, missing inputs, tool receipts, and history progressively. A long trace is valuable for audit but should not become noise in the primary conversation.

## Persistence

Fields, sessions, answers, evidence packets, and tool runs use stable identifiers. A later question can therefore reuse verified field history while retaining the original source and time. Updated evidence creates a new version; it does not rewrite the historical answer.

## Implementation status

| Layer | Implemented | Tested | Frozen benchmark evidence | Known limit |
|---|---|---|---|---|
| Question/field framing | Yes | Field context and route contracts | RC3 input-lineage and field-binding traces were complete | Trace completeness is not a human answer-quality judgment; cases had no executable geometry |
| Retrieval | Yes, BM25F + bigrams + KG query expansion | Corpus, BM25F, KG-expansion, and evidence tests | RC3 surfaced 22/26 expected positive sources and 46/50 required patterns | Pure lexical + KG (no dense vector index); retrieval presence is not answer use or quality |
| Graph search | Yes, manifest-bound multi-path JSON composition (`1,882` nodes / `4,101` edges) | Manifest, checksum, collision, provenance, exact-name, query-expansion, and routed retrieval tests | Relationship hints in governed arm | Graph relationships remain vocabulary/context hints rather than field or decision evidence |
| Capability execution | Mixed by capability/surface; calculator has a bounded chat planner | Calculator executor/service/registry and natural-language end-to-end tests; adapter fixtures | RC3 invoked 16 typed tool results per full-arm trial; frozen parser 14/16, typed-payload audit 16/16 | Parser sensitivity is not a replacement result; live adapters were not exercised and registration does not prove every capability is chat-available |
| Validation/intervention | Yes | Evidence/safety regressions | RC3 retained verifier, hold, rewrite, fallback, and guard traces | RC3 made zero automated semantic judgments, so activation cannot be interpreted as improvement |
| Trace/persistence | Yes locally | Storage, field-event, and trace tests | RC3 completed 8,676 observations with nine verified retention bundles | Public-safe projection excludes answers, prompts, context, and private identifiers |

See [Capabilities](capabilities.md) for status vocabulary and the repository's
[academic benchmark and system review](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/open-agronomy-benchmark-system-review-20260813.md)
for detailed evidence and the upgrade plan.
