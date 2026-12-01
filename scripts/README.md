# Operator and maintenance scripts

## Purpose and status

`scripts/` contains user launch/setup commands, deterministic builders, audits, benchmark runners, packaging tools, ingestion workflows, and narrow recovery utilities. Script names reflect workflow history; read `--help` and the owning contract before execution. Many scripts write ignored artifacts under `outputs/`.

## Workflow groups

| Group | Representative entry points | Boundary |
|---|---|---|
| Local browser | `run_cockpit.py`, `download_model.py` | Local setup and launch; model download requires network |
| Operator readiness | `audit_runtime_corpus.py`, `audit_final_benchmark_readiness.py`, `audit_open_agronomy_benchmark_v3_readiness.py`, `run_offline_cold_start_audit.py` | Audits/preflights do not equal performance proof or human authorization |
| Tools/data | `smoke_*`, `build_prairie_spatial_pack.py`, `verify_prairie_spatial_pack.py` | Fixture/provider and package contracts, not field truth |
| Ingestion/build | `ingest_*`, `build_*corpus*`, geospatial builders | Require source, rights, hashes, deterministic outputs |
| Evaluation | `run_open_agronomy_benchmark.py`, `run_open_agronomy_benchmark_v2.py`, `run_observed_system_rehearsal.py`, `run_benchmark_capability_conformance.py`, v2/v3 audits, model matrix, judges, analyzers | Preserve identities and separation; v2 dry execution, capability conformance, and observed-system rehearsal are harness QA, not performance evidence |
| Release evaluation foundation | `run_release_evaluation.py`, `analyze_release_evaluation.py` | Registry-bound product checks (`release_evaluation_v1.json`, `core-608`, `--final-suite --deduplicate-questions`, opt-in `--process-policy persistent_worker`, batched Colab L4 `llama-server -np 8`); one analyzer for retained reports, origin-pure 6-axis `domain_expert_scorecard` (`scorecard-summary.md`), source inventory, optional private criterion metrics, sealed diagnostics and synthetic panel fixtures; semantic review remains explicit |
| Workspace profiling | `profile_workspace_backend.py`, `profile_workspace_model.py`, `profile_frontend_build.mjs` | Synthetic local timing and build receipts; never agronomic quality, provider availability, or a release latency budget |
| Optional field imagery | `inspect_field_imagery.py`, `analyze_field_imagery.py`, `collect_imagery_assessment.py` | Public HLS discovery/chips and bounded research acquisition; explicit online mode, saved polygon and outside-checkout private cache |
| Geospatial foundation | `discover_field_sources.py`, `analyze_field_terrain.py` | Keyless-first source metadata discovery; offline local DTM processing with contextual extent, optional PyFlwDir environment, source-bound GeoTIFF/JSON and unknown edge/TWI support |
| Imagery research | `assess_field_imagery.py`, `probe_imagery_model.py` | Source/split-bound labels and frozen encoder CPU/MPS diagnostics; no runtime activation or operational prediction |
| Packaging/release | `audit_release_candidate_checkout.py`, `capture_release_environment.py`, `build_public_repository.py`, edge manifest/container/SBOM scripts | Curated scope only; no private/generated state; the Python environment receipt observes range resolution and is not a portable lock |
| Field source preparation | `prepare_field_sources.py`, `prepare_cscap_intake.py`, `rehearse_field_source_imports.py` | Hash-pinned source-only study groups and offline product-path rehearsal; no benchmark answers or automatic geometry |
| Recovery/storage | `migrate_field_source_blobs.py`, backup primitives in `server/storage/backup.py` | Back up first; explicit reversible SQLite source deduplication, logical read-only dry run by default; no automatic deletion or vacuum |

## Inputs and outputs

Scripts should accept explicit paths/identities, resolve repository-relative defaults through `_path_bootstrap.py`/package helpers, and write receipts next to outputs. Never rely on an ambiguous current directory for destructive or release work.

## Non-active physical-method candidate

`build_production_foundations_supplement.py --store-id physical-method-context-v1`
builds exactly two reviewed physical-method paraphrases. It requires the
chapter registry, seed and support receipt plus explicit read-only
`--chapter-evidence-root` and `--chapter-review-receipt` paths. The ignored
custody packet contains selected rendered DOM, not original HTTP bytes or
article XML. Missing custody, changed review/source/span pins, unknown rights
or expanded scope fail before output creation. No network or generation runs.

```bash
PYTHONPATH=src .venv/bin/python scripts/build_production_foundations_supplement.py \
  --store-id physical-method-context-v1 \
  --seed data/seed/physical_method_context_v1.jsonl \
  --sources data/manifests/physical_method_chapter_sources_v1.json \
  --support-receipt data/manifests/physical_method_chapter_support_v1.json \
  --chapter-evidence-root "$AGRONOMY_CHAPTER_PACKET" \
  --chapter-review-receipt "$AGRONOMY_CHAPTER_REVIEW" \
  --output outputs/physical-method-rebuild/v1
```

The nonselectable `rag_physical_method_candidate.yaml` loads attributed
paraphrases as method context. U.S. provenance remains distinct from reviewed
Canada/U.S. physical applicability. One source suffices only for the reviewed
water method under its distinct schema. Legacy source rules are unchanged.
No default profile, field authority, training or evaluation admission follows.

## Invariants

For a wording correction confined to existing project context records,
`build_active_offline_corpus.py --refresh-project-context-from <previous-store>
--output <new-store>` verifies the complete previous release before generating
a separate store. It preserves external shards, duplicate membership and source
receipts byte for byte, regenerates project source hashes and the quality ledger,
and rejects ID or duplicate changes requiring a full raw-source rebuild. Inspect
the result before replacing the active store, then rebuild the composite runtime
policy and run corpus, provenance and retrieval gates. The base composite builder
does not replay the separate Ask Science context admission: preserve that
hash-bound overlay and the current config when refreshing the active store.
Confirm that only the project shard and active-store hashes change in the policy.
Refresh the active runtime profile's policy and knowledge-release manifest pins
in `configs/runtime_profiles.json` before testing app startup.
This is a source wording
maintenance path; it does not admit new external evidence or evaluation content.

- Builders are deterministic where source bytes/config are fixed.
- Preflights and audits do not generate, judge, mutate authority, or claim readiness beyond their stated gate.
- Benchmark runners preserve exact questions, responses, identities, and traces in ignored run bundles.
- External diagnostics are frozen once and are not iteratively tuned.
- Network use and credentials are explicit.
- Recovery tools never overwrite canonical input or promote their output.
- Public-package builders include only manifest-selected paths and reject forbidden prefixes.

## Add a script

1. Prefer a thin CLI over package logic; put reusable behavior in `src/agronomy_agent/`.
2. Provide a module docstring, `--help`, typed arguments, explicit defaults, and non-zero failure exit.
3. Fail before partial writes where possible; write to a new target and emit a receipt.
4. Preserve source/config/version/hash identity and minimize absolute paths in shareable output.
5. Add unit tests for argument validation and core contracts.
6. Document network, mutations, output location, resume/idempotency, and recovery.

## Validation

```bash
PYTHONPATH=src .venv/bin/python -m compileall -q scripts
PYTHONPATH=src .venv/bin/python scripts/check_public_docs.py
PYTHONPATH=src .venv/bin/python -m pytest -q
```

Run a script-specific fixture/preflight before any expensive, networked, or release execution.

## Optional field imagery

`analyze_field_imagery.py` processes one HLS S30/L30 scene from a WGS84
GeoJSON Point, Polygon or Feature. It records native-grid/asset identity, QA,
observed NDVI/NDMI and an authenticated preview in a private cache. A point
defaults to its containing native pixel; `--sampling-mode point_buffer
--sample-radius-m 60` selects a 60 m sampling radius with fractional pixel
weights. Point support stays separate from saved geometry and is not field area.
HLS needs `requirements/requirements-imagery.txt` in an isolated worker environment. Sentinel-2 C1 polygon processing additionally needs `requirements/requirements-geospatial.txt`. Set
`AGRONOMY_AGENT_IMAGERY_CACHE_ROOT` to a private directory outside the checkout
and `AGRONOMY_AGENT_IMAGERY_PYTHON` to that environment's absolute executable
Python path before launching the app. Both are required for the UI analysis
panel. The app starts the worker with a narrow environment; normal application
credentials and private overlays are not forwarded. Offline mode reuses only an
exact verified cache entry; `--online` on the standalone CLI permits public
STAC and COG requests. Unsaved geometry is not usable, and a point cannot stand
in for a field boundary. See the [field-data operator guide](../docs/public/operations/field-data-pilot.md).

The worker is also available as `python -m agronomy_agent.imagery_worker`.
Cache admission defaults to 2 GiB logical capacity and a 1 GiB free-space
reserve, with a shared process-held writer lock and typed capacity refusal.
`--max-cache-bytes`, `--min-free-bytes` and `--budget-root` expose the standalone
policy; the server supplies operator settings rather than accepting them from
requests. Cached reads do not require new-write admission. No automatic
eviction occurs. The operator guide documents the matching server settings and
source-blob migration, including SQLite sidecar and physical-size limits.

`collect_imagery_assessment.py` plans a frozen label-protocol cohort by default
and fetches bounded public HLS imagery only with `--online`. Use an explicit
outside-checkout `--cache-root` and a new output path; keep raw labels and
assessment answers isolated from runtime retrieval. `assess_field_imagery.py`
requires an explicit source and frozen protocol, never overwrites an output,
and scores only that research task/split. `probe_imagery_model.py` requires a
pinned local snapshot and an isolated environment with
`requirements/requirements-imagery-models.txt`. It supervises batch-one CPU/MPS probes with
120-second stage deadlines, an 8 GiB RSS limit, and a 64 MiB observed
system-swap-growth stop. A successful CPU cell does not erase an MPS failure.
Feature generation and fixed-readout scores are experimental receipts, not
field diagnosis, yield prediction in the app, or serving-profile activation.

`build_public_repository.py` materializes only the explicit public manifest
allowlist, rejects forbidden paths and machine-local path literals, and honors
`SOURCE_DATE_EPOCH` for a reproducible receipt timestamp. It never treats the
whole `configs/` or `data/` tree as public by default.
On supported macOS filesystems it uses APFS copy-on-write clones to avoid
duplicating the large corpus during local builds, falling back to ordinary
copies elsewhere. Destination files have independent inodes; writing either
copy cannot change the other. The builder still computes every output hash.
Use `--check` for routine scope/hash validation without a staging tree. When
materialization itself needs checking, use `--verify --receipt <new-json-path>`:
the builder compares copied bytes with the source pins, verifies derived
inventory/receipt hashes, retires only its fresh successful stage and retains
failed or interrupted stages under `outputs/public-repository-verification`.
A process-held lock admits one verification at a time; two retained stages
block new verification until the operator reviews them. Reserve package bytes
plus the builder's 1 GiB floor and other outstanding work before that mode.
Use `--destination` when a downstream consumer needs a retained tree. Existing
receipt paths are never overwritten.

`build_edge_runtime_manifest.py` regenerates the container runtime inventory
for the selected active RAG profile. Because its contract hashes governed
runtime trees, regenerate it only after the final code/config/data/docs inputs
are stable; do not edit `container/runtime_manifest.json` by hand. An unchanged
contract retains its prior generated timestamp.

## Workspace profiling

Private benchmark retention uses independent copy-on-write clones when the
filesystem supports them and copies otherwise. It verifies bytes before atomic
publication. New bundles require the ordinary-copy payload, public projection
and a 1 GiB free-space margin (`--min-free-bytes` adjusts that margin). An exact
existing bundle can be verified and reused without a new space admission.

`profile_workspace_backend.py` creates an isolated synthetic SQLite database in a
new output directory. It measures cold/warm API calls and a mock production-core
turn, captures cProfile summaries and stage spans, hashes controlling inputs,
and retains failed cells. It makes no model or public-provider calls. `--help`
lists adjustable synthetic session/turn counts and warm repeats.

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python \
  scripts/profile_workspace_backend.py \
  --output-dir /tmp/open-agronomy-backend-profile-new
```

`profile_workspace_model.py` requires `--execute-local-pinned` and a separately
provisioned revision-pinned snapshot. It forces Hugging Face offline mode,
executes two synthetic questions through the typed core, and retains timing,
stage, selected token, and local memory measurements without answer text in its
receipt. A parent process enforces the worker deadline, kills the worker process
group on expiry, and preserves the last receipt with interrupted cells. Both
workspace profilers disable inherited private-knowledge overlays and record that
policy, so synthetic diagnostics cannot read machine-local private references.
A local `llama-server` runtime (Metal, Vulkan, CUDA, or CPU) and provisioned
GGUF weights are required for model profiling; no cloud provider is contacted.

```bash
HF_HUB_CACHE=/absolute/local/hf-cache/hub HF_HUB_OFFLINE=1 \
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python \
  scripts/profile_workspace_model.py --execute-local-pinned \
  --output-dir /tmp/open-agronomy-model-profile-new \
  --max-tokens 120 --deadline-seconds 900
```

`profile_frontend_build.mjs` reports raw and gzip bytes plus SHA-256 for the
completed `frontend/dist` JS/CSS files. Run it after `npm run build` with
`node scripts/profile_frontend_build.mjs` from the repository root, or pass a
different build directory as its positional argument. See the [workspace customization guide](../docs/public/developer/customizing-the-harness.md)
and the [bounded backend findings](../docs/reviews/artifacts/ui-backend-findings-20260927.md).
## CSCAP typed intake candidate

`prepare_cscap_intake.py` prepares the captured CC0 Sustainable Corn CAP
workbook into one small CSV and 18 exact plot mappings for Arlington, Wisconsin,
2011–2015. Its source contract is
`data/manifests/cscap_arl_intake_v1.json`. Supply the existing captured workbook
and publisher metadata directory; the command never downloads them:

```bash
PYTHONPATH=src .venv/bin/python scripts/prepare_cscap_intake.py \
  --raw-root <existing-cscap-capture-directory> \
  --output-dir outputs/<new-cscap-review-bundle>
```

The 90 source plot-year records retain crop-specific moisture bases, missing
cells, native treatment codes, source-row/column locators and exact byte hashes.
Each mapping selects one experimental plot through the existing table import
contract. Do not associate these archival study records with a farmer's current
field. Commit and query require a dedicated field context whose persisted
`metadata.research_context` exactly matches the prepared mapping's
`research_context` (`kind: historical_research`, source ID, study site and plot
ID). A research-sounding display name or request-only metadata is insufficient.
Older prepared mappings require regeneration into a new review directory;
preserve their original receipts. This guard does not authorize activation.
The bundle remains a review candidate: it adds no RAG chunks, active
profile, training material or evaluation gold. Scenario and trend evaluations
need the evaluation owner's separate source/split review; repeated plots and
seasons are dependent, and descriptive means do not establish treatment effects.

## Production foundations candidate

The separate Ask Science candidate uses the same bounded builder with
`--store-id ask-science-context-v1`,
`--seed data/seed/ask_science_context_v1.jsonl`, and
`--sources data/manifests/ask_science_sources_v1.json`, writing to a new output
directory. Its checked-in two-row release is at
`data/derived/rag/offline_agronomy/ask_science/v1/store_manifest.json`;
`configs/rag_ask_science_candidate.yaml` is an explicit, nonselectable test
profile. The corn economics card is scoped to Ontario; its US/Ontario study
provenance and historical-price boundary remain explicit. US applicability is
deferred because this slice does not represent mixed country/subdivision scope.
Weather uncertainty retains the Daymet V4 release
described in 2021. Article-level CC BY attribution and sealed source/text/span
hashes are retained in the registry. Only project-authored context is included;
raw papers, datasets, figures and evaluation scenarios stay outside retrieval.
The registry records the remaining 18 knowledge cards as deferred and the
quality/access holds separately. Its 30 exposed scenarios remain development
candidates: direct DOI separation does not establish trial independence or a
holdout. The versioned decision in
`data/manifests/ask_science_context_admission_v2.json` admits only these two
summaries as context in the default profile; the candidate registry, seed and
test profile preserve their original provenance. Evaluation-suite admission
still requires the evaluation owner's review. Deterministic retrieval tests
establish neither model performance nor agronomic validity.

`build_production_foundations_supplement.py` builds the nine-card, source-linked
context release from `data/seed/production_foundations_v1.jsonl` and its
external-source registry. The external snapshots are inspected and hash
recorded but not copied into the public package. The builder refuses a
nonempty output directory; save a prior candidate before rebuilding.
For the separate v2 method candidate, pass
`--seed data/seed/production_foundations_methods_v2.jsonl`,
`--sources data/manifests/production_foundations_sources_v2.json`,
`--support-receipt data/manifests/production_foundations_method_support_v2.json`,
`--store-id production-foundations-method-v2`, and a new output directory.
Compose its profile with `--supplement-store` pointing at that release
manifest. The checked-in v2 config and policy are non-active and source-hash
bound.
`build_production_foundations_profile.py` composes an ignored candidate profile
by default. The checked-in `configs/rag_production_foundations_candidate.yaml`
and companion policy are nonselectable development artifacts. Writing the
builder outputs to `configs/rag.yaml` and the active policy would be a separate
admission step requiring a qualified answer-quality result, updated
`runtime_profiles.json` hashes, and full validation; this comparison did not
authorize that step.

The exposed development probes are:

```bash
PYTHONPATH=src .venv/bin/python scripts/evaluate_production_foundations_retrieval.py \
  --config configs/rag_production_foundations_candidate.yaml \
  --output outputs/production-foundations-retrieval.json
PYTHONPATH=src .venv/bin/python scripts/run_production_foundations_development.py \
  --rag-config configs/rag_production_foundations_candidate.yaml \
  --max-tokens 320 \
  --output-dir outputs/production-foundations-model
```

The second command requires the pinned local Gemma GGUF weights and local
`llama-server` runtime.
Both are development diagnostics; compare against an independently captured
baseline and inspect saved answers rather than treating a numeric substring
proxy as a correctness score. Output destinations must be new and empty. The
separate `data/eval/production_foundations_confirmation_v1.jsonl` probes the
versioned typed-calculation follow-up through this same runner. The current
deterministic registry/executor gate is:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_benchmark_capability_conformance.py \
  --contract configs/benchmark_capability_conformance_v5.json
```

The v1–v4 contracts are retained as historical evidence and intentionally fail
current-version conformance. The [follow-up record](../docs/reviews/production-foundations-benchmark-20260927.md)
distinguishes calculator gain from corpus gain and records interrupted model
runs as incomplete.

The [source-distinct efficacy audit](../docs/reviews/production-foundations-efficacy-audit-20260927.md)
uses the same runner with `--cases data/eval/production_foundations_transfer_v1.jsonl`
or `--cases data/eval/production_foundations_topic_confirmation_v1.jsonl`.
Run matched active and candidate profiles in separate empty output directories
at `--max-tokens 320`, then inspect every answer and the selected document
IDs. In an isolated worktree, point `HF_HOME` and `HF_HUB_CACHE` at an already
provisioned model cache explicitly; no answer run downloads weights. These
exposed cases and nonblinded reports are development diagnostics.

## Observed-system rehearsal

`run_observed_system_rehearsal.py` executes one question through the same typed
production core used by the cockpit and retains its SQLite trace plus a JSON
result. It does not load case expectations, score an answer, or emit a
claim-eligible result. The smallest offline deterministic rehearsal is:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_observed_system_rehearsal.py \
  --output-dir /tmp/open-agronomy-observed-rehearsal \
  --question "Convert a fertilizer rate of 100 lb/ac to kg/ha." \
  --mode agronomic_rag \
  --model-id mock \
  --rag-config configs/rag.yaml
```

`prepare_v3_competence_candidate.py` downloads or accepts the revision-pinned
AI71 CSV, verifies its exact bytes and schema, retains all 800 row
dispositions, derives the exposed 72-case regional lane, and writes ignored
local input receipts. It never modifies or satisfies the sealed-v3 holdout.

`run_v3_competence_candidate.py` deterministically expands those inputs into
the frozen 17,640-observation Gemma/Luna matrix and emits its identity manifest.
Its deterministic dry run exercises the complete append/resume matrix without
making model claims. Real `--execute` requires an importable production-core
executor, an append-only ledger, a current matrix-bound authorization, and runs
every observation in a separately killable child process. Planning or dry
running the matrix does not generate or judge the cohort.

`audit_guard_route_replay.py` replays the 154 guard-eligible exposed Canadian
cases through the production execution core with the mock model, retains each
17-stage trace, and fails if any required local guard is absent. It measures
routing and trace completeness only, not answer quality.

Supported product modes are `baseline`, `agronomic_rag`, and `mock` when both
retrieval components are enabled. `agronomic_rag` additionally supports the
four named retrieval configurations `retrieval_neither`,
`retrieval_document_only`, `retrieval_graph_only`, and `retrieval_both`. These
are real controls on the typed production request, and each retrieval stage
records whether it completed, completed with no result, or was disabled by the
arm. All other stages in the 17-stage production topology remain enabled and
receipted.

The 2×2 supports reachability, isolation, and contamination QA; it is not a v3
performance result. Raw-model, kernel-only, and non-retrieval component
ablations remain deliberately unsupported by this adapter. The script exercises
the server answer pipeline, not HTTP/auth wrappers, hosted-message augmentation,
frontend presentation, image-research routes, or the legacy
`agent.generate_answer` evaluation path.

## Benchmark release scripts

`audit_final_benchmark_readiness.py` validates the frozen RC3 development-rerun
plan without generation or judging. The completed checkpoint used a clean
committed checkout, matching
environment/public-package receipts, model snapshots, source/corpus gates,
fresh per-model/per-trial destinations, and a real suite-bound egress receipt.
The checked-in egress template cannot pass. RC3 requires the schema-v4 exact
global taxonomy and phase/arm payload map plus exact suite-case,
runtime-artifact, and static-prompt contract hashes: raw gets only the frozen
question; baseline adds the prompt; kernel adds synthetic field context; the
RAG candidate adds selected public document excerpts and public graph evidence;
only RAG verification is admitted, with question, prompt, selected documents,
candidate draft, and verifier evidence. Deterministic tools stay local and
bypass Luna. Farmer records, private field
history, credentials, and whole local corpus files remain forbidden.

The runner forced private knowledge disabled in its environment and in every
child evaluation. RC3 had no judge payload class, rejected judge calibration,
and never emitted `--judge`; `judge_seed` was inert identity with application
`not_requested`. Each completed run command included both
`--resume-partial-runs` and `--reuse-complete-runs`, which remain bound to exact
run identity and durable receipts. The preflight authorized only the declared
exposed-and-tuned-suite `development_rerun_nonclaim`; it is not authorization to
append observations to the completed identity. RC1, RC2, and RC3 now remain
frozen historical identities.

`audit_open_agronomy_benchmark_v3_readiness.py` validates the public v3
protocol, exact 17-stage production topology, absence of plaintext holdout
material, private holdout commitment, and judge calibration. The checked-in
commitment and calibration templates are expected to block. The audit does not
create human authority, read private cases, run models, or score answers.

`build_benchmark_retention_bundle.py` creates a content-addressed private bundle
and a minimized public-safe linkage export. `run_benchmark_capability_conformance.py`
executes deterministic capability fixtures through the canonical registry.
Neither tool establishes model quality or agronomic correctness.

Retention accepts regular zero-byte evidence, excludes only the reserved
`.eval_run.lock` coordination file, rejects symbolic links and non-regular
experiment entries, and verifies the staged content-addressed bundle before it
is atomically published.

## Failure modes

Missing inputs, identity mismatch, non-empty destination, insufficient authority, unavailable network/provider, dirty release state, checksum drift, and insufficient disk should stop with a diagnostic. Do not automatically delete or overwrite evidence to make a rerun pass.

## Offline answer-intervention diagnostics

`replay_harness_interventions.py --input <trace.jsonl> --output <new-receipt.json>`
reads retained benchmark `answer_stages.v1` rows or observed-system rehearsal
JSON. It validates captured stage hashes and reports draft/editor/final text
changes without calling a model or modifying the input. Exact verifier evidence
and route must be present for shadow claim-risk assessment; absent fields remain
unavailable. Output contains input and implementation hashes, not raw answer
text or local input paths. The output must be new. Changed text and risk flags
are not intervention regret scores, semantic quality, or causal evidence. The
frozen document/graph rehearsal matrix remains unchanged.

`profile_workspace_backend.py` also compares complete saved-transcript loading
with the bounded eight-turn read on the same synthetic session. These are
storage timings; they do not establish an end-to-end speedup or model throughput.

`run_portable_harness_diagnostic.py --run-id <new-id> --output-dir <new-dir>`
freezes a public-only, exposed diagnostic manifest without executing models.
`--execute` runs paired active and experimental METHOD profiles through the
product core with a pinned, pre-provisioned local GGUF model (`llama-server`). `--include-direct-reference`
adds a fixed minimal-prompt comparison; this bundled comparison cannot isolate
retrieval from intervention effects. `--include-continuity`,
`--include-long-context`, and `--include-cache` add synthetic infrastructure
checks. Cache parity repeats identical retained prompt bytes separately from
product answer quality. The runner disables private overlays, retains raw answer
stages and exact prompts, records failures and timeouts, and permits `--resume`
only when its manifest matches. Use synthetic/public questions only: retained
prompts and SQLite traces are not automatically safe to publish. These exposed
cases cannot establish held-out competence or promote a runtime profile.
A completed executor is not proof of model availability. Draft generation and
final product eligibility are recorded separately; an editor backend error
invalidates final product quality while retaining a successfully generated draft.

## DEM preparation before terrain derivatives

`analyze_field_terrain.py` defaults to `--preprocessing auto`: actual 1 m DTM inputs receive a configurable 5×5 focal mean followed by bilinear 5 m resampling before all derivatives. Other cell sizes stay native; `--preprocessing native` supplies a comparison, and explicit `focal_mean_5m` rejects non-1 m inputs. `--focal-window-cells` accepts odd widths 3–31. The native read budget includes a real-data halo; voids and insufficient source context are refused. Source pixels and processing-grid outputs are retained with separate grids/roles. See the [operator guide](../docs/public/operations/geospatial-foundation.md) for methods, parameters and scientific limits.


## Sentinel-2 polygon preprocessing

`analyze_field_imagery.py --provider sentinel2-c1-earth-search` uses the optional geospatial environment and the shared private imagery cache. It defaults offline; `--online` permits one bounded scene query and COG windows. `--cloud-buffer-m` defaults to 60 m and `--edge-buffer-m` to 20 m. The source-specific 20 m product retains native DN/per-band validity and explicitly uses B8A for NDVI/NDMI. Point/HLS context options are rejected. See the [operator guide](../docs/public/operations/geospatial-foundation.md#sentinel-2-collection-1-polygon-operator) for full usage and scientific limits.

### Bounded imagery selection

`select_field_imagery.py plan` freezes up to eight candidates (default three) and an explicit `--index`, `--support`, `--min-valid-fraction` policy. `run --plan` uses the existing private cache and source processors, retaining every failure and refusing a complete winner while any candidate is unavailable. Both require a new `--output` path and explicit `--online` for egress. Run-level COG payload/request limits supplement storage and per-scene limits; they are not a whole-job deadline. See the [selection operator guide](../docs/public/operations/geospatial-foundation.md#select-imagery-by-valid-field-support) for commands, exit statuses and scientific limits.

## Release evaluation foundation

Use the [canonical operator guide](../docs/public/operations/release-evaluation.md)
for `ci`, `smoke`, `baseline` and `release` profiles, exact-identity resume,
retention and offline analysis. The registry controls required components,
cohorts, trials and comparison limits. CI uses a mock backend and cannot
establish Gemma behavior. Full model profiles retain answer-level evidence
privately; publication uses the aggregate projection after inspection.

## Publication privacy

Run `PYTHONPATH=src python scripts/audit_publication_privacy.py --staged` before
committing publication candidates. It inspects exact Git index bytes, including
type changes, so an unstaged cleanup cannot conceal a staged disclosure. CI
checks all indexed files; curated package and source-distribution validation and
source/rendered documentation audits also reject common personal filesystem
locations. Diagnostics retain file/line/rule identifiers, never matched values.
Benchmark hardware and performance measurements remain valid evidence. Public
source URLs are distinguished from local filesystem locations.

The optional `.githooks/pre-commit` runs the staged check. If no existing custom
hook chain needs preserving, enable it with `git config core.hooksPath .githooks`;
otherwise add the audit command to that chain. Use Python 3.11 or later (or the
repository environment). Hooks are local Git configuration and are not installed
by cloning. CI is a second guard, not protection against an initial public push.

Keep original private artifacts intact. Publish separately reviewed derivatives
with source hashes and provenance when disclosure removal is needed; do not
rewrite frozen evidence or use a blanket staging command on a dirty research
checkout. The text gate handles common macOS/Linux/Windows home and volume paths,
JSON slash/ASCII unicode escapes, HTML entities and percent encoding. It is not
an OCR, archive inspection or universal personal-data sanitizer.

### Short document-source passages

`ingest_document_sources.py` keeps the default minimum of 50 words per chunk.
A source registry may set `ingest_policy.min_chunk_words` to an integer from
20 through the configured `max_words` for explicitly reviewed, complete short
passages. The effective minimum is recorded in extraction metadata. This
changes chunk size only; source permission, provenance and retrieval admission
checks still apply. Text cleanup rejoins hyphenation only across a single line
break and preserves suspended compounds such as “macro- and mesopores”.
