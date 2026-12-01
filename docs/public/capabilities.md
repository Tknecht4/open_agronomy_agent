# Capability status

Capability claims use five separate questions:

1. **Implemented:** executable code exists on a supported path.
2. **Available:** required model, asset, credential, provider, network, and configuration are present now.
3. **Tested:** a named automated or operator contract has been exercised.
4. **Benchmark-exercised:** a frozen benchmark actually invoked the capability through the claimed interface.
5. **Validated:** evidence supports the intended real-world claim. No current capability is validated as agronomist-equivalent or field-outcome reliable.

These states must not be collapsed into a single checkmark.

## Capability matrix

| Capability | Implementation | Availability | Test evidence | Benchmark evidence | Known limit |
|---|---|---|---|---|---|
| Cross-platform local generation (`llama-server` / GGUF) | Backend-managed `llama-server` sidecar + OpenAI-compatible HTTP SSE client (`AGRONOMY_LLM_BASE_URL` override, drop-in `.gguf`, optional `--mmproj`) | Apple Silicon (Metal), Windows (Vulkan/CUDA/CPU), and Linux (CUDA/CPU); requires explicit GGUF provisioning (e.g. Gemma 4 E2B ~3 GB or E4B ~5 GB) | Backend, lifecycle, model-profile, streaming, and service contracts | Historical frozen assessments (Sept 26 `d43ade7`, Nov 17 `ea615e4`) evaluated earlier MLX runtimes; post-migration GGUF runs require fresh receipts | Model output is advisory; risk-tiered streaming holds `high`/`regulated` turns until verified; no competence approval |
| Optional local & external models | Selectable pinned Gemma 4 E4B profile, user drop-in `<app_data_dir>/models/*.gguf`, or external Ollama/LM Studio via `AGRONOMY_LLM_BASE_URL` | Download and verify through local Model settings or configure external URL | Profile, catalog, and model-selection contracts | Historical E4B snapshot evaluated in the frozen November three-model comparison | Benchmark results apply only to the evaluated source, backend, and settings |
| Governed BM25F + KG retrieval | Policy partition + multi-field BM25F/bigram lexical index (`local_index.py`) with upstream KG query expansion (`knowledge_factory.py`) | `1,306` clean startup chunks across 59 admitted sources; optional private overlay local only | Corpus governance, BM25F, KG-expansion, and retrieval tests | Historical RC3 expected-source presence: 22/26 positive probes; required patterns: 46/50 | Pure lexical + KG (no dense vector search); presence is not relevance, use, answer quality, or local calibration |
| Knowledge graph search | Manifest-bound multi-graph composition (`1,882` nodes / `4,101` edges) with name/token search and upstream BM25F query expansion | Curated Canadian seed (`98` nodes / `186` edges) and rebuilt SoilWise (`1,784` nodes / `3,915` edges, 87.3% connected) manifests are present | Manifest, checksum, collision, provenance, expansion, and retrieval tests | Governed context included graph hits | Graph authority roles are contextual vocabulary hints; a relationship is not a field observation or recommendation |
| Agronomic calculator | Typed decimal executor (46 operations, conformance v5), CLI/API adapters, and bounded explicit-request planner | Offline with supplied inputs | Deterministic operations, services, registry parity, and natural-language end-to-end path | RC1 route failed at 0/16; RC3 full-system frozen parser scored 14/16 and typed-payload audit found 16/16 within tolerance | The audit exposes two unit-alias false negatives; it is not a replacement for the frozen result and the calculator does not choose target rates |
| Guard capabilities | Registry-planned decision checks | Offline | Planner/guard/evidence regressions | Frozen RC3: 134/154; September 26 assessment of `d43ade7`: 154/154 production replay with 17-stage receipts | Completeness is a trace contract, not evidence that each intervention improved the answer |
| Weather and climate adapters | NASA POWER, Daymet and related adapters | Network/provider/cache dependent | Offline-fixture/readiness smokes | Adapters traced, not live-executed in RC1 | Gridded context is not field sensor or guaranteed forecast |
| Soil/crop map adapters | App-managed Spatial Data Packs (`prairie-dss-v1`, `field-location-v1`, `canada-context-boundaries-v1`) and public soil/crop-cover adapters | Varies by installed pack, network, geography | Fixture, package, offline-location, and intersection gates | No primary executable-geometry cases | Map class/component is a regional prior |
| Statistics adapters | Canadian/US regional statistics paths | Snapshot/cache/provider dependent | Fixture/readiness tests | Not live-executed in RC1 | Regional distributions do not establish a field value |
| Label metadata adapters | PMRA/EPA metadata search paths | Network/cache/provider/jurisdiction dependent | Fixture/readiness tests | Not live-executed in RC1 | Metadata is not the current full label or legal interpretation |
| Field history & backups | Append-oriented field/session/event persistence and full `.zip` workspace backup/restore | Local SQLite runtime (`server/storage/` + `workspace_backup_service.py`) | Field event, measurement, `.zip` backup/restore, and storage tests | Lineage regression lane | User records are observations; reuse must preserve time/source |
| Offline/field-LAN | Explicit offline network mode, TLS/pairing path | Requires built client, trusted cert, operator setup | Launcher/topology/package tests | Not portable-field outcome proof | A lab topology is not an independently witnessed field deployment |
| Release evaluation & 6-axis scorecard | Canonical runner/analyzer, `--final-suite` deduplication, `core-608` cohort, origin-pure 6-axis `domain_expert_scorecard` (`scorecard-summary.md`), and batched Colab L4 (`llama-server -np 8`) execution | Offline analysis available; model execution requires separate provisioning and authorization | Guarded termination, exposure, resume, deduplication, scorecard, and terminal-seal controls | Existing frozen results retain their original source/arm/runtime identities; post-migration runs require fresh receipts | Entry-point exposure is not final prompt consumption; descriptive scorecards do not grant promotion or domain qualification |

The frozen September 26 assessment also tested Gemma 3 270M as a historical
comparator: its full-system verifier fell back or degraded in 148/241 cases in
every trial. It is not the current fast profile. Open Agronomy Agent is a
local-only runtime using SQLite and local filesystem storage.

## Source of truth

The canonical internal capability registry supplies shared IDs, policies, executors, the generic HTTP/CLI dispatch path, Agno loading, readiness identity, and the generated documentation catalog. Parity tests compare the independent router, Agno, and readiness inventories. Status claims fail closed: natural-language availability requires named conversational-path test evidence, and registry-level benchmark exercise requires a frozen per-capability execution receipt. RC3 supplies system-level observations and selected trace contracts, but it does not automatically promote the registry's individual benchmark-exercised flags. Public-adapter preflight rules exist, but their individual natural-language flags remain false until selection, execution, evidence admission, and final-answer use are each tested. Some ergonomic named CLI parsers and legacy HTTP argument normalizers remain explicit adapters; they are tested, but are not generated wholesale from the registry. This page deliberately reports broad capability families; the exact catalog is checked against the runtime registry on every documentation build. The checker can also validate an exported registry manifest supplied with `--capability-manifest`.

See the exact [generated capability catalog](capability-catalog.md), [Tools and adapters](tools-and-adapters.md), and the [developer extension guide](developer/extending.md).
