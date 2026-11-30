# Open Agronomy Agent repository architecture

This document is the shortest reliable map from a repository checkout to the
code that answers a question. It describes the current source tree, not every
historical experiment retained in Git.

## Product request path

```text
React cockpit
  -> FastAPI routes                         src/agronomy_agent/server/app.py
  -> chat/application orchestration         server/services/chat_service.py
  -> typed production request/result        execution_core.py
  -> route and decision contract             router.py, decision_contract.py
  -> field/session context                   field_context_compiler.py, query_context.py
  -> governed documents and graph            agent.py, agno_runtime/, corpus_governance.py
  -> registered deterministic capabilities  capability_registry.py, capability_planner.py,
                                             tool_planner.py, local_tools.py, tools/
  -> prompt and local generation             agent.py, inference/ (managed llama-server / HTTP SSE)
  -> verification and consequence policy     answer_verifier.py, answer_safety.py,
                                             answerability.py, high_consequence.py
  -> risk-tiered SSE stream and trace        answer_renderer.py, execution_core.py, server/routers/sessions.py
  -> persistence                             server/storage/
```

`server/services/chat_service.py::execute_agent_request` is the supported
product execution seam. The compatibility `run_turn` facade calls that seam.
The ordered 17-stage receipt in `execution_core.py` describes what the product
path observed; it is not a second agent implementation.

## Source ownership

| Area | Canonical owner | Notes |
|---|---|---|
| Product composition | `server/app.py`, `server/deps.py`, `server/auth.py`, `server/routers/` | Thin FastAPI factory, `lifespan`-managed `llama-server` sidecar, local auth/pairing, and domain HTTP routers (`system`, `sessions`, `fields`, `geo`) |
| Conversational execution | `server/services/chat_service.py` | Product orchestration, risk-tiered live SSE streaming (`low`/`medium` stream live; `high`/`regulated` hold until verified), and stage observations |
| Agronomy kernel & local inference | `agent.py`, `inference/` | Resource loading, prompt construction, managed cross-platform `llama-server` (GGUF on Metal/Vulkan/CUDA/CPU) + OpenAI-compatible HTTP SSE client (`AGRONOMY_LLM_BASE_URL` override, drop-in `.gguf`, optional `--mmproj`) |
| Planning/routing | `router.py`, `decision_contract.py`, `capability_planner.py`, `tool_planner.py` | Router classifies; planners own capability selection |
| Evidence/retrieval | `evidence_*.py`, `context_packer.py`, `agno_runtime/{local_index,knowledge_factory,knowledge_graph}.py`, `corpus_governance.py` | Multi-field BM25F + bigram lexical index (`1,306` clean startup rows across 59 admitted sources) with upstream SoilWise (`1,784` nodes / `3,915` edges) + Canadian seed (`98` nodes / `186` edges) KG query expansion; preserves provenance, applicability, authority, and admission |
| Candidate general-method transfer | `method_context.py`, `query_context.py`, `decision_contract.py` | Country-scoped method obligations and source/applicability separation; active profile has no method release |
| Safety/verification | `answerability.py`, `answer_verifier.py`, `answer_safety.py`, `high_consequence.py` | Validation cannot create evidence or current authority |
| Deterministic tools | `agronomic_calculations.py`, `local_tools.py`, `tools/` | Supported calculations bypass model drafting |
| Supplied arithmetic inputs | `arithmetic_input_roles.py`, `foundation_math_parser.py`, `seed_establishment.py`, `supplied_water_parser.py`, `supplied_model_parser.py`, `supplied_model_arithmetic.py`, `request_scope.py` | Shared noncapturing operand names; typed parsers retain numeric/unit validation and whole-request guards retain additional work |
| Public adapters | `local_tools.py`, `server/services/chat_service.py` | Network/cache/jurisdiction dependent; unavailable is a typed state |
| Persistence | `server/storage/db.py`, `server/storage/{sqlite_base,schema,session_store,local_workspace_store,field_store,backup}.py` | Local SQLite only; serializes cursor scopes on its shared connection with outermost commit/rollback ownership, atomic personal workspace creation, and crash-safe `.zip` backup/restore via `server/services/workspace_backup_service.py` |
| Local runtime services | `server/observability.py`, `server/services/knowledge_coverage_service.py`, `server/services/spatial_pack_service.py` | Local structured access logging, installed offline corpus/graph inventory, and app-managed offline Spatial Data Packs under `<app_data_dir>/spatial-packs/` |
| Training helpers | `training/` | Offline maintainer tooling only; no current Canadian source is training-authorized |
| UI | `frontend/src/` | React cockpit, map, field state, and answer evidence |
| Reviewed field tables | `field_data.py`, `server/storage/field_data_store.py`, `server/storage/field_source_blobs.py`, `field_data_capability.py` | Bounded intake, workspace-scoped compressed original bytes, immutable mappings, private field queries and registered result lineage; explicit reversible SQLite migration |
| Source preparation | `field_source_preparation.py` | Pinned research-source adapters, row dispositions and reviewable mappings; separate from runtime and benchmark gold |
| Anonymous imagery | `field_imagery.py`, `imagery_analytics.py`, `imagery_sampling.py`, `imagery_receipts.py`, `imagery_store.py`, `imagery_budget.py`, `imagery_worker.py`, `server/services/imagery_service.py`, `server/field_data_routes.py` | Saved input geometry is distinct from statistical support: native point pixel, explicit point buffer, or field polygon. Optional isolated worker, storage admission, private source-bound chips, QA/NDVI/NDMI and authenticated previews; no operational yield prediction |
| Shared geospatial foundation | `geospatial/geometry.py`, `vector_io.py`, `catalog.py`, `discovery.py`, `raster.py`, `terrain.py` | Shapely/PyProj/GDAL geometry and imports; keyless-first raster metadata catalog/discovery; shared native support and float64 statistics used by HLS and terrain. Optional local DTM CLI prepares 1 m DEMs with SciPy focal mean then Rasterio 5 m bilinear resampling before PyFlwDir on contextual terrain, exports native/processed GeoTIFFs and JSON and retains edge/flat/void uncertainty. No HTTP terrain execution or automatic DEM acquisition |
| Imagery research | `imagery_assessment.py`, `imagery_models.py`, `scripts/assess_field_imagery.py`, `scripts/probe_imagery_model.py` | Frozen label/split assessments and bounded CPU/MPS encoder probes; outputs remain research evidence, not serving capability or active model profile |
| Operator workflows | `scripts/` | Thin CLIs around package contracts; generated outputs belong under ignored paths |

The nonselectable production-foundations method candidate adds seven reviewed,
project-authored METHOD rows to typed retrieval and context. They carry a
source-support receipt and general-method scope, not complete-answer or
field-action authority. An experimental answer appendix failed the independent
holdout safety gate and was removed. The ordinary generation, verification,
safety, and high-consequence paths handle the entire request.

## Harnesses and what they prove

Evaluation surfaces retain distinct execution and evidence contracts. The
source-bound catalog is `scripts/analyze_release_evaluation.py --inventory`;
inventory does not execute tests or inference.

1. `run_open_agronomy_benchmark.py` and `evals.py` execute the historical
   four-arm development harness through `agent.generate_answer`. It retains
   rich paired outputs and remains useful for exposed regression evidence, but
   it is not the complete persisted cockpit topology.
2. `execute_agent_request` plus `benchmark_rehearsal.py` exercise the same
   typed execution core as the cockpit and emit 17-stage receipts. This is the
   parity surface for product-path QA.
3. `run_v3_competence_candidate.py` freezes a larger candidate matrix and
   process/ledger contracts. A real production executor and current authority
   are still required; its dry run is orchestration QA, not model evidence.
4. `run_release_evaluation.py` loads `configs/release_evaluation_v1.json`,
   `configs/release_evaluation_core_608_v1.json` (`core-608`), or
   `--final-suite` (`configs/final_evaluation_suite_v1.json`, with optional
   `--deduplicate-questions` via `final_evaluation.py`) and composes
   instrument, capability, retrieval, field-data, product-contract and
   performance checks with scenario execution through `execute_agent_request`.
   `release_evaluation.py` owns validated plans and identities,
   `release_eval_executor.py` owns isolated persisted product cells (including
   opt-in `--process-policy persistent_worker`),
   `release_eval_runner.py` owns workers (including batched Colab L4
   `llama-server -np 8` runs) and immutable retention,
   `release_eval_analysis.py` owns lane-specific summaries and matched gates,
   `release_eval_model_metrics.py` owns fixed-denominator metrics and the
   origin-pure 6-axis `domain_expert_scorecard` (`scorecard-summary.md`,
   zeroing canned verifier fallbacks on unconditional Model Expertise), and
   `release_eval_reanalysis.py` verifies and recomputes retained evidence offline.
   Raw and kernel reference arms remain ablations with their own execution
   boundaries; synthetic backend faults run only with declared mock cases.
   Evaluation gold stays in the controller and never enters worker retrieval,
   prompts or training. Engineering status cannot establish domain competence.
   See the [canonical operator guide](../operations/release-evaluation.md).

The release runner freezes optional controller rubric/policy bytes before
dispatch and validates actual task exposure and observed identities separately
from the planned cell. A matching entry-point request does not prove final prompt
consumption or equal raw/full recipes. Call-scoped draft/editor termination
receipts preserve length failures and required unknowns through offline analysis.
Its opt-in stop policy retains the original clock, contains owned worker groups
and requires a terminal disposition seal. Closeout timing ends at sampled final
read verification before terminal durability publication; disk polling is not an
atomic quota, and external lease cleanup is outside this contract. No model or
domain qualification follows from these offline controls.

The existing analyzer also binds optional private criterion reviews and project
scoring policies, sealed six-cell diagnostic readouts and synthetic development
panel fixtures. `release_eval_model_metrics.py` owns descriptive fixed-denominator
aggregation; `release_eval_diagnostic_inputs.py` owns the bounded closeout
projection. Sidecars preserve original release gates and historical numeric
scores. The v2 deterministic executor and v3 explicit-executor planner have no
qualified canonical production causal-arm adapter. Question inventories and
feedback review summaries are separate from executed evaluation evidence.

The September two-Gemma assessment used the first surface because it is the
complete retained model-comparison harness. Its results therefore support the
QA/QC merge and model-specific diagnostics, not a product-parity or sealed-v3
claim.

## Historical small-model findings

The frozen September two-Gemma assessment found these benefits from
deterministic and selective components:

- typed calculations bypass generation and reached 16/16 in every full-system
  trial;
- 60 evidence-sufficiency holds, 16 deterministic tool results, and four
  discriminating clarifications reduce the number of cases that require a
  draft;
- explicit field context and governed retrieval improve source availability
  without allowing regional priors to become field truth;
- guard planning reached 154/154 trace completeness; and
- claim/action-level verification can preserve supported text instead of
  suppressing an entire answer.

That checkpoint still relied heavily on fallback: 148/241 full-system
cases for Gemma 3 270M and 98–100/241 for Gemma 4 E2B. Gemma 4 also varied in
27 full-system cases across otherwise deterministic trials. Improving those
two boundaries motivated later repairs. These counts describe that frozen
checkpoint and do not measure the current runtime. The current raw/full-system
comparison uses the complete release-evaluation suite; its source identities,
coverage and pending reviews are recorded separately in the
[evaluation operator guide](../operations/release-evaluation.md).

## Configuration and data authority

- Active defaults: `configs/model.yaml`, `configs/rag.yaml`, and
  `configs/runtime_profiles.json`.
- Historical benchmark/config bytes remain immutable evidence; presence does
  not make them selectable.
- Runtime corpus authority comes from policy/manifests, not directory names.
- `data/eval/` never becomes retrieval or training material.
- The repository currently tracks about 988 MiB of data. Moving the large NRCS
  release to an external, content-addressed distribution is a packaging
  project, not an ordinary deletion.

## Test layers

| Layer | Command | Purpose |
|---|---|---|
| Python contracts | `PYTHONPATH=src .venv/bin/python -m pytest -q` | Unit, service, storage, governance, benchmark, and release contracts |
| Frontend | `npm test`, `npm run typecheck`, `npm run build` in `frontend/` | UI behavior and buildability |
| Documentation | `scripts/check_public_docs.py`; `mkdocs build --strict` | Link, publication-scope, generated-contract, and rendering checks |
| Runtime corpus | `audit_runtime_corpus.py`; successor quality/retrieval audits | Rights, hashes, locators, admission, and retrieval baselines |
| Product trace | `audit_guard_route_replay.py` | Current-code routing and 17-stage receipt completeness |

Delete a test only after identifying the contract it protects and proving that
another test exercises the same public seam and failure mode. Test-file count
is not a useful cleanup target by itself.

## Known structural debt

- `server/app.py`, `server/storage/db.py`, `answer_verifier.py`, `agent.py`, and
  `chat_service.py` are large ownership boundaries that should be split by
  stable domain interfaces, not mechanically by line count.
- The legacy four-arm evaluator and product execution core remain distinct.
- Model-backed v3 execution has a frozen matrix/ledger but no canonical real
  executor adapter.
- Active, historical, candidate, and template configs share a mostly flat
  directory because frozen hashes constrain moves.
- Large runtime data dominates clone size and should eventually be distributed
  as a verified release asset or dataset package.

See `AGENTS.md` for safe repository work and
`docs/reviews/repository-cleanup-investigation-20260926.md` for the current
cleanup backlog and evidence status.

## Bounded conversations

Sessions retain complete local transcripts and an immutable general/field/example
identity. The product turn boundary authorizes that identity before compiling
server-owned recent turns. `server/services/conversation_context.py` injects a
bounded, explicitly non-evidentiary conversation block at final prompt assembly;
`server/services/conversation_scope.py` controls scope. Current governed evidence
and requested output reserve take priority over history. The existing 17-stage
execution topology is retained: policy/version, included turn identities and the
budget receipt hash bind this change within evidence selection and prompt
assembly. This is a new prompt policy, so it requires a new evaluation run identity;
old single-turn results do not validate multi-turn behavior or model portability.

The managed `llama-server` backend exposes exact template token counts
(`/apply-template` + `/tokenize`), dynamic native capacity and vision
capabilities (`/props`), prefix KV caching (`cache_prompt`), and per-call phase
timings (`timings`). External OpenAI-compatible servers may omit native
tokenization or timing endpoints; the UI labels estimates and missing
measurements instead of inferring native capacity or speed from streamed display
events. The full saved transcript and the active model window are separate
representations.


### Shared optical processing

`geospatial/cog.py` and `geospatial/products.py` own bounded range transfer and the existing imagery-cache admission/publication lifecycle for HLS and Sentinel-2. `geospatial/raster.py` owns fractional support, reductions and index preview rendering. `sentinel2_analytics.py` orchestrates the optional polygon operator; `geospatial/sentinel2.py` owns C1 metadata/header admission, source-anchored 20 m preparation, SCL masks and independent whole/interior support. `imagery_worker.py` dispatches source-specific operators without reusing HLS corrections for Sentinel-2. The field imagery workspace and `server/imagery_job_routes.py` expose single-scene Sentinel-2 polygon analysis through durable jobs, authenticated previews and map overlays. Sentinel-2 points, multipart analysis and temporal registration products remain outside that contract. Native per-band inputs and processed products remain separately hashed; processing support grants no runtime corpus or training authority.

`imagery_selection.py` and `imagery_selection_worker.py` add an optional two-step operator: freeze a bounded candidate list, then assess every candidate using existing provider processors and `geospatial/scene_quality.py`. Explicit per-index support policy, deterministic coverage ranking, unknown-preserving decisions and source-bound receipts are shared across HLS and Sentinel-2. `geospatial/cog.py` owns invocation-scoped transfer/request accounting; this workflow adds no cache or serving endpoint.


`imagery_receipts.py` owns the shared current HLS point/polygon index-support
contract. The app service applies it to cached analysis, worker readback and direct
previews; the browser checks support before rendering. File hashes alone do not
qualify a scientific observation. `server/storage/backup.py` separately validates
snapshot-to-artifact references and transforms store-owned absolute paths only in
a staged relocated restore, whose identity is bound by the restore journal. See
`docs/reviews/system-reliability-audit-20260929.md` for reproduced gaps and remaining
worker, multi-store recovery and scientific qualification limits.
