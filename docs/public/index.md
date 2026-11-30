# Open Agronomy Agent

Open Agronomy Agent is a cross-platform, local-first field workspace and customizable research-agent foundation running on **Apple Silicon (Metal)**, **Windows (Vulkan, CUDA, or CPU)**, and **Linux (CUDA or CPU)**. Ask a general question without inventing field facts, then map a field polygon when its own records, location, and history matter. The system joins a backend-managed `llama-server` (GGUF) runtime, risk-tiered live SSE token streaming, governed BM25F + knowledge-graph retrieval, deterministic calculations, verification, and an auditable trace—all launched with one command.

The software is source-available under **PolyForm Noncommercial 1.0.0** for permitted non-commercial uses, including research and evaluation, and the institutional purposes listed in the licence. Read [Licensing and permitted use](licensing.md) for the standard terms, separate data rights, and preserved earlier Apache grants.

It is not an agronomist replacement or a regulatory, diagnostic, or field-outcome authority. Its central design rule is to preserve the difference between **observation**, **model output**, and **interpretation**.

![Compact general chat and calculator example, with no field selected](assets/workspace.png)

*Compact general chat and calculator example with synthetic inputs; no field is selected or personal record shown.* [Use the workspace](operations/workspace.md) · [Run it locally](operations/local-browser-setup.md) · [Customize the agent](developer/customizing-the-harness.md)

## One local workspace

| View | Primary task | Boundary |
|---|---|---|
| **Questions** | Ask general or field-scoped questions with risk-tiered live SSE streaming and inspect inline **Sources & checks** | An unknown field value stays unknown. Sources & checks shows observed evidence and trace, not proof of correctness. |
| **Farms** | Expand a farm, draw or edit polygon field boundaries inline, confirm offline location in one click, and open Overview, Imagery, Soil & terrain, Records, or Data tables | Mapped layers and calculated acreage are context/estimates, not measurements. |
| **Data management** | Install and verify app-managed offline Spatial Data Packs, inspect private session references, and view corpus and adapter readiness | Private inspection does not admit a source to the shared corpus or training. |
| **Privacy** | Review local-first data boundaries and download or restore full `.zip` workspace backups | Local SQLite and artifacts stay on device; restoring a `.zip` backup explicitly replaces current workspace state. |

The [workspace guide](operations/workspace.md) covers polygon field setup, inline boundary editing, Spatial Data Packs, `.zip` backup/restore, and inline evidence review. The [customization guide](developer/customizing-the-harness.md) maps GGUF/OpenAI-compatible models, source, graph, capability, UI, and evaluation extension seams.

<div class="system-flow" aria-label="High-level request flow">
  <span>Field question<br><small>context + history</small></span><b aria-hidden="true">→</b>
  <span>Route and frame<br><small>intent + consequence</small></span><b aria-hidden="true">→</b>
  <span>Collect evidence<br><small>BM25F + KG + tools</small></span><b aria-hidden="true">→</b>
  <span>Local GGUF draft<br><small>managed llama-server</small></span><b aria-hidden="true">→</b>
  <span>Stream, verify &amp; trace<br><small>risk-tiered SSE + sources</small></span>
</div>

## Current status at a glance

| Capability | Implemented | Automated tests | Frozen benchmark evidence | Boundary |
|---|---|---|---|---|
| Cross-platform local generation | Yes, backend-managed `llama-server` (GGUF) on Metal, Vulkan, CUDA, and CPU, plus optional `AGRONOMY_LLM_BASE_URL` and drop-in `.gguf` / `--mmproj` | Inference backend, model-profile, streaming, and service contracts | Frozen September 26 A100 assessment of `d43ade7` (MLX) and Nov 17 `ea615e4` comparison retained as historical records | Model output is advisory; frozen assessments describe their original evaluated source and runtime, not the post-migration GGUF runtime |
| Governed BM25F + KG retrieval | Yes, `1,306` clean startup chunks across 59 admitted sources with multi-field BM25F + bigram scoring and upstream KG query expansion | Retrieval, BM25F, KG-expansion, and corpus-policy tests | Historical RC3 surfaced the expected source in 22/26 positive probes and 46/50 required patterns | Retrieval is pure lexical + KG (not dense vector search); retrieval presence is not answer use, quality, or field truth |
| Knowledge graphs | Two manifest-bound JSON graphs: SoilWise (`1,784` nodes / `3,915` edges, 87.3% connected) and Canadian seed (`98` nodes / `186` edges) | Manifest, checksum, collision, provenance, expansion, and routing tests | Graph hints present in governed arm | Relationship context and query-expansion hints, not decision authority; runtime profiles require admitted manifests |
| Structured calculator | Typed offline executor (46 operations, conformance v5) plus bounded explicit-request planner | Deterministic, service, and natural-language end-to-end tests | The frozen September 26 system at `d43ade7` scored 16/16 in every trial for both assessed models | Computes supplied inputs only; does not validate target selection or broader advice quality |
| Public adapters | Several provider/cache contracts exist | Offline-fixture and readiness tests | Traced but live service orchestration not executed | Optional, date/provider/jurisdiction dependent |
| Field history, backups & traces | Local SQLite persistence, append-only records, `.zip` workspace backup/restore, and trace APIs | Field-event, storage, backup/restore, and service tests | Interface/lineage lanes exercised | Local records remain private; historical trace does not validate a later answer |
| Spatial Data Packs | App-managed local packs installed from UI or CLI (`prairie-dss-v1`, `field-location-v1`, `canada-context-boundaries-v1`) | Package, offline-location, and intersection gates | Not a primary RC1 geometry capability | Mapped historical prior, not a soil sample or point truth |
| Risk-tiered streaming & verification | `low`/`medium` risk turns stream SSE tokens live; `high`/`regulated` turns hold until verified; selective verification preserves supported claims | Safety, verifier, and streaming regression tests | Historical RC3 retained verifier, hold, rewrite, fallback, and guard traces | Activation counts do not establish whether answers improved; validation cannot create evidence |

“Automated tests” means a named contract has coverage, not that every combination or live provider was exercised. RC1 and RC3 retain their historical identities. The frozen September 26 two-Gemma assessment evaluated commit `d43ade7`; its report was added afterward and does not describe the present checkout or alter that evaluated system identity.

## Where to go

- [System architecture](architecture.md): request lifecycle, trust boundary, model independence, and traces.
- [Capabilities](capabilities.md): status vocabulary and capability matrix.
- [Knowledge and data](knowledge-and-data.md): source admission, retrieval, graphs, and geospatial priors.
- [Tools and adapters](tools-and-adapters.md): calculator, public adapters, offline behavior, and extension rules.
- [Evaluation](evaluation.md): development instruments, historical arms, and claim limits.
- [Release evaluation operator guide](operations/release-evaluation.md): the versioned foundation runner, product scenarios, retained baselines, and matched regression gates.
- [Frozen September 26 two-Gemma assessment](two-gemma-colab-assessment-20260926.md): A100 results at `d43ade7`, merge decision, residual fallback dependence, and reproducibility limits.
- [RC3 development checkpoint](development-benchmark-rc3-20260815/README.md): paper, scientific figures, public-safe measurements, and reproducibility receipts.
- [Developer guide](developer/index.md): code map and how to add a graph, tool, source, or service.
- [Customizing the harness](developer/customizing-the-harness.md): supported fork seams, data ingestion paths, profiling, and public packaging.
- [Workspace guide](operations/workspace.md): questions, field records, private references, and offline recovery.
- [Local browser setup](operations/local-browser-setup.md), [offline operation](offline-operation.md), and [containers](operations/containers.md).
- [Governance](governance.md): privacy, egress, licensing, contribution, and publication boundaries.

## Safety and data boundary

Do not use the system as the sole basis for pesticide use, legal compliance, diagnosis, fertilizer prescription, financial commitment, or another high-consequence action. Confirm current labels/regulations and representative field evidence and involve a qualified local professional when warranted.

Runtime databases, traces, model caches, raw benchmark answers, private overlays, credentials, and generated spatial databases are excluded from this documentation site. The [historical raw experiment catalog](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/artifacts/experiment-raw-archive-20260928/catalog.json) identifies selected artifacts retained in a verified private archive by source commit and hash. Earlier Git commits may still expose the original bytes; this public site alone cannot replay the answer-level grades.
