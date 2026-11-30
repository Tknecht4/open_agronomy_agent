# Release evaluation foundation

`scripts/run_release_evaluation.py` is the single entry point for the versioned
engineering release suite in `configs/release_evaluation_v1.json`. It combines
instrument, capability, retrieval, field-data, product-contract and performance
checks with persisted scenarios through the application's
`execute_agent_request` boundary. These are development and regression evidence.
Neither engineering completion, automated grading, nor supplied human review
establishes field efficacy or agronomist equivalence.

Inspect execution surfaces through the same analysis entry point:

```bash
PYTHONPATH=src .venv/bin/python scripts/analyze_release_evaluation.py --inventory
```

This hashes declared runner/module/test consumers and distinguishes the current
release path, historical four-arm runner, v2 deterministic contract QA, v3
explicit-executor orchestration and question metadata inventory. It executes no
tests or inference. The v2 production causal-arm adapter and a canonical v3
real-product adapter remain unqualified; their planners and fixture tests cannot
substitute for those integrations. Historical runners retain their original
constructs and are not renamed as production competence instruments.

## Profiles and execution

| Profile | Backend | Trials per case | Component performance repeats | Purpose |
|---|---|---:|---:|---|
| `ci` | Mock | 1 | 5 | Deterministic engineering checks; no Gemma or domain-quality claim |
| `smoke` | `llama-server` (GGUF) | 1 | 5 | Bounded local model execution; permits a case limit and cannot earn a full release pass |
| `baseline` | `llama-server` (GGUF) | 2 | 20 | Complete retained reference on a verified local GGUF model |
| `release` | `llama-server` (GGUF) | 2 | 20 | Complete candidate plus compatible retained reference comparison |

### Core Agronomy Cohort (`core-608`) & `--final-suite` deduplication

Two curated high-coverage entry points supplement the default 292-case registry (`configs/release_evaluation_v1.json`):

1. **Core Agronomy Cohort (`configs/release_evaluation_core_608_v1.json`):** Runs the 608-case cohort (560 original cases + 48 refusal and crop-scope regressions) across raw and full-system arms with pinned GGUF profiles (`--model-config configs/model.yaml` for Gemma 4 E2B or `--model-config configs/model_gemma4_e4b.yaml` for Gemma 4 E4B), optional `--raw-max-tokens` override, and opt-in `--process-policy persistent_worker` to eliminate per-cell Python cold-start overhead while preserving cell isolation and zero cross-case KV cache reuse.
2. **Full catalog (`--final-suite`):** Loads `configs/final_evaluation_suite_v1.json` covering every JSONL input in `data/eval/` plus retained scientific, CCA, refusal/crop-scope, and V3 bundles. Pass `--deduplicate-questions` (implemented in `final_evaluation.py`) to avoid re-generating identical question/arm/trial texts across overlapping suites while preserving exact per-suite `final_suite_coverage` receipts.

Inspect the full plan before dispatch:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --final-suite --deduplicate-questions --dry-run

PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --registry configs/release_evaluation_core_608_v1.json \
  --profile baseline --model-config configs/model.yaml --dry-run
```

The catalog in `configs/final_evaluation_suite_v1.json` accounts for every
JSONL input in `data/eval/` and the retained scientific, CCA,
refusal/crop-scope, and V3 input bundles. Missing files, changed row counts,
changed pinned hashes, and uncataloged inputs stop planning. The catalog pins
the scientific, CCA, and refusal/crop-scope inputs under the private
`outputs/evaluation-inputs/final-evaluation-suite-v1/` directory. Restore
controller inputs at the catalog's paths using the exact pinned bytes. The V3
inputs can be rebuilt using the pinned input preparation procedure in the
[evaluation contract](../evaluation.md#public-v3-competence-candidate).

The model scenario plan includes both external question sets, historical
development variants, the regional V3 questions, and the current harness. It
uses the revision-pinned native `configs/model.yaml` configuration, two trials,
and raw and production arms. Declared synthetic fault cases exercise the
production arm with a mock fault in both trials. The runner also executes the
required engineering components, including the 96 field-data cases and the
retrieval suite's 21 executable cases and one declared blocked spatial-source
entry. The AgroQA source copy is bound to the matching question and
reference pairs in the prepared AgroQA suite. The separately governed V3 causal
matrix and hosted comparator retain their own execution contracts.

When a final run is requested and the model is provisioned, use a fresh private
output directory. Allow for the full matrix's runtime and retention, including
private prompts, outputs, and traces:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --final-suite --run-id final-harness-v1 --output-dir outputs/final-harness-v1
```

The final mode defaults to `baseline`. For a matched candidate comparison,
use `--profile release --reference` with a retained complete final-suite
report on the same catalog. The final path rejects CI, smoke, and case limits.
Read `final_suite_coverage` in the retained report. Missing or failed cells
and incomplete components block whole-suite coverage. Engineering and
comparison checks can fail even after all observations have been collected.
The nine pinned seed-rate records with an unspecified survival basis still run,
and their original numeric scores and failed assertions are retained as
historical diagnostics. Their obsolete reference expectations are outside the
final numeric and engineering gates. The current seed fixtures and all other
checks retain their normal gates.
The ordinary profiles below still support routine engineering and local model
checks.

Run from the repository root in the supported Python environment. Inspect the
plan without executing a model:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile baseline --run-id baseline-v1 --dry-run
```

CI needs no model download. Each execution needs a new output directory:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile ci --run-id ci-v1 --output-dir /tmp/open-agronomy-ci-v1

PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile smoke --limit 4 --run-id smoke-v1 \
  --output-dir /tmp/open-agronomy-smoke-v1
```

Local `llama-server` (GGUF) runs require the configured, SHA-256-verified GGUF
weights and pinned `llama-server` binary (or an explicit external endpoint) on a
compatible runtime (macOS Metal, Windows Vulkan/CUDA/CPU, or Linux CUDA/CPU).
The runner does not silently download weights during evaluation. Freeze
executable source before starting a full baseline; retain its complete
directory privately:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile baseline --run-id baseline-v1 \
  --output-dir /tmp/open-agronomy-baseline-v1

PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile release --run-id candidate-v1 \
  --reference /tmp/open-agronomy-baseline-v1/report.json \
  --output-dir /tmp/open-agronomy-candidate-v1
```

A release requires a complete matching baseline or release reference. A mock CI
run, limited smoke, partial ledger or incompatible report cannot substitute.
Blocking execution and comparison gates return a nonzero exit. Inspect both
`status` and `domain_status`; `engineering_pass` is an engineering disposition.
`smoke_complete` remains a bounded execution disposition.

## What is measured

The registry currently contains 36 exposed harness scenarios and 256 exposed
legacy successor-development agronomy cases. Mechanical assertions test routing,
tool binding, field/history corrections, evidence and authority boundaries,
ordered stage receipts and persistence. The instrument checks include numeric
value, unit, negation and empty-contract controls. Retrieval reports positive
recall and negative-control compliance with separate denominators. Dependent
field bundles, turns and repeated trials are counted separately from scenario
families and do not constitute independent domain evidence.

The default arm is `production_full`. The supported arm machinery also allows
raw and kernel ablations in a versioned registry; reference arms retain their own
execution boundaries and do not receive fabricated production stage receipts.
Declared synthetic backend faults are restricted to mock scenarios. Actual
model failures remain actual failed observations.

Production-turn latency and model memory measurements are separate from mock
backend/storage component profiling. The backend comparison has ten named warm
latency gates: `health_warm`, `configs_warm`, `geo_layers_warm`,
`fields_list_warm`, `sessions_list_warm`, `field_history_warm`,
`sessions_list_seeded_warm`, `full_session_history_read_warm`,
`bounded_session_history_read_warm` and `core_mock_warm`. Each needs at least 20
eligible samples in both full-model runs, matching hardware/environment identity
and no more than the registry's 1.25 p95 latency ratio. Missing cells or samples
block this comparison; a pooled mean cannot replace a named gate. CI and smoke
collect five repeats as diagnostics and cannot qualify these full comparison
gates. These mock backend/storage timings do not measure model inference.

Reports retain missing measurements and sample denominators. GPU results apply
to their recorded runtime and cannot establish native Mac latency or memory
budgets.

The full-turn timer includes native model preparation/loading, product execution,
editing and persistence; it excludes worker-process startup. Native first-token
timing starts inside generation and can exclude loading performed earlier during
prompt counting. It is not cold-request time to first token. The existing
`model.load_or_reuse` stage times lazy wrapper setup, while queue, template and
prefill stage entries can be skipped placeholders with zero duration. Read their
states in the private stage receipts; a public zero for these spans does not
establish a measured zero cost. Native load and generation statistics are retained
separately in each turn's model-execution receipt.

Generation termination is recorded for each call. Draft and attempted editor
calls retain separate provider finish reasons, token counts and caps. An
unchanged or rejected editor output still represents an attempted generation;
missing terminal evidence remains unknown. A genuinely skipped generation can
be not applicable. Token count, an outer run cap or a copied provider receipt
cannot establish a stop reason. Reanalysis preserves recorded length failures
and refuses contradictory known terminal evidence.

The cell executor retains an exclusive completed-draft sidecar before verification
or turn persistence. Its Python-only observation hook is absent from HTTP inputs
and defaults to no observation in ordinary product calls. The bounded sidecar
binds the case, arm, trial, configuration and source bytes; it preserves available
draft text and call receipts after a downstream failure. It does not establish a
final answer, complete product topology or successful termination. Failed writes
stop that cell without retry, and missing evidence remains unknown. These private
artifacts contain prompts and drafts and stay outside the public package.

The same optional evaluation boundary records the editor separately: explicit
no-call, dispatch intent, returned output, or failed/unknown. Dispatch intent
does not prove invocation, and a missing checkpoint does not prove no call.
Returned editor text is retained before rewrite assessment or selection, so a
rejected, unchanged or empty rewrite and a later persistence failure cannot
erase an observed return. Native editor attribution requires its own model and
revision, effective configuration, resolved snapshot and fresh call statistics;
draft identity or configuration alone is insufficient. Private checkpoint
payloads retain prompts and raw output; product metadata carries their
content-addressed summary only. Checkpoint or observation failures stop the cell
without retry and cannot turn unknown execution into a successful observation.

### Provider diagnostics

Packed public excerpts can retain PDF line breaks. Their complete rendered
source prefix, corpus membership and rights are checked before hosted dispatch;
a source ID mentioned in a planning note is not the excerpt. Guard notes and
graph hints are packed as complete records within their slot budgets, with
omitted identities recorded in the context budget report. Dropping a record
does not establish its fact or remove an application authority requirement.

The draft quantity screen distinguishes valid calendar dates from scalar
amounts for explicit calendar-event questions. ISO and English named-month
forms may identify the same full date; changing a date, inventing a year or
reusing date digits as a physical quantity is not authorized by that match.
An explicitly requested fictional fertilizer illustration has a separate,
bounded internal check for labelled mass fractions, nutrient identity,
consistent mass/area bases and arithmetic. It does not validate a real product,
choose a field target or provide a general algebra proof. Other claims still
need their normal evidence and authority checks.

The production calculator separately handles supplied P/K elemental-to-oxide
basis conversions, two-term apparent nutrient balances, and liquid-product
totals. It checks named inputs and units instead of accepting a derived number
because it resembles a source number. Conflicting bases, factors or operands
need clarification. These results retain their arithmetic-only boundary, and
the final renderer replays the current calculation before preserving its
answer. An apparent balance is not a measured soil change; product quantity
is not carrier volume or permission to apply. Other unsupported arithmetic
remains outside this bounded capability.

Mechanism and differential-evidence explanations use whole-request intent.
A topic word alone does not require a field-management checklist. Actual field
diagnosis, product permission and follow-up action requests retain their
evidence requirements. Targeted repairs and deterministic replay are software
evidence; new model behavior requires the complete source-bound campaign.

The optional App Server integration is a nonqualifying diagnostic boundary.
An explicitly selected version-3 registry
(`open_agronomy_agent.release_evaluation_registry.v3`) can wire
`codex_app_server` into the canonical runner's existing profiles for
`raw_model` and `production_full`. The default version-1 registry and its
local `llama-server` (GGUF) execution are unchanged. The diagnostic registry requires four
content-pinned controls under `external_generation`: `authorization`, `suite`,
`artifacts` and `static_prompts`. Each declares a repository-relative `path`
and `sha256`. Controls bind the actual source and complete case inventory,
are frozen before dispatch, and are rechecked before later cells. Effective
per-trial configuration hashes select separately bound grants.

This does not activate an HTTP route, select a new product model, grant egress
authority, or qualify native provider weights. A hosted revision must be
explicitly `null`. An attributed provider return is recorded separately from
native model eligibility; missing effective output limits, terminal evidence
and weight identity remain unknown. Native revision, editor and termination
requirements remain unchanged. Lazy phase factories let valid deterministic
bypasses avoid provider construction. A failed turn stops its dependent
conversation, retaining the observed prefix instead of dispatching later turns
without their antecedent.
Retain application-message and transport-instruction hashes separately: the
App Server text-only control also changes its raw-reference prompt recipe.

The version-one canonical case contract binds the first question, supplied facts
and exact compiled messages. Before dispatch, the runner checks the suite hash,
unambiguous case IDs, first question, compiled fact hash and exact first raw
message hash. The versioned `external_admission` record in the retained plan and
`--dry-run` output lists the planned follow-up count per affected case and marks
provider follow-ups unsupported. Production messages still undergo the exact
per-call validation after compilation. Retained follow-up turns do not by themselves admit
changed provider questions, history transcripts or updated facts. A raw history
transcript also differs from the admitted single-user message shape; the provider
client accepts one turn per instance. Deterministic product follow-ups may still
complete locally. Extending hosted conversation coverage requires a versioned
turn-aware contract, reviewed per-turn payloads, fresh single-use clients and a
new whole hosted assessment. A successor should bind each ordered user turn,
resolved question, fact snapshot and phase to its case and trial. History needs
a reviewed render policy and provenance for each included prior answer, since
fresh provider returns cannot be frozen as text in advance. A new client must
admit each phase after validation and close on success or failure. Run negative
controls for stale, reordered and cross-trial history, changed facts and missing
predecessors before authorizing dispatch. A contract rejection is an instrument
failure and retained evidence of the portion that ran.

A live diagnostic needs fresh source-bound authorization for the exact cases,
compiled prompts, synthetic facts, selected licensed evidence and verification
payloads. Legacy authorizations do not grant the current production recipe or
additional payload classes. Private records, controller references and whole
corpora are excluded. Deterministic bypasses remain local and do not require
provider construction. A rejected egress contract is a failed observation.

A canonical diagnostic can opt into
`open_agronomy_agent.render_bound_artifact_contract.v1` and the corresponding
version-2 egress envelope to describe an unchanged historical rendering. The
wrapper retains the strict public artifact inventory and adds a frozen,
source-bound render profile compiled through the actual product path. The
consumer checks public source membership, renderer bytes, document policy,
graph neighbors, exact message/evidence hashes and every delivered occurrence.
It accepts complete renderings or exact prefixes without changing model inputs;
character and row bounds charge every occurrence. Version-1 envelopes retain
their existing strict validation and cannot downgrade a render-bound contract.

Delivery provenance records the actual source-body prefix length. A header-only
fragment has zero delivered source characters and receives no source-body
evidence credit. An incomplete header has controller-inferred identity only:
graph fragments require the original ordered, budget-bound slot; document and
guard fragments require a unique header in the original selected context.
Ambiguous or unframed fragments fail. Complete source text and profile templates
stay in the controller; sanitized receipts retain hashes, positions and delivery
states. This mechanism grants no additional payload class, first-turn or
follow-up scope, scoring authority, or native model qualification. A comparison
using different transport versions must disclose that difference and retain the
original failed attempts as pipeline evidence.

Check the actual account transport with a neutral generation before a complete
collection; a catalog listing or thread handshake alone is insufficient. An
isolated command may be pinned in the private model configuration under
`app_server_command`. The returned instruction-source list must remain empty;
do not allow global instructions merely to make a run proceed.

Current App Server `turn/start` responses contain only a turn. When an explicit
thread binding is absent there, a matching `turn/started` notification and the
matching completed notification are required before accepting its output.
Settings notifications must retain the selected model, requested effort,
dedicated working directory, read-only network-disabled sandbox and no active
permission profile. Only the known warnings for intentionally denied global
instructions and disabled Code Mode are admitted and recorded. Unknown warnings,
foreign events, changed authentication and forbidden tool items, including
terminal-only items, still fail. Attributed moderation and sparse account quota
metadata remain provider observations; they do not grant application authority
or establish a category meaning, effective output cap or available quota.
Model-bound typed-tool results remain unsupported and are rejected; admitting
them requires a separately reviewed payload contract and authorization.

Keep provider-requested settings separate from returned evidence. A returned
thread model selection does not identify immutable weights; a completed turn
does not prove EOS, absence of truncation or enforcement of an output-token
ceiling. Effective reasoning effort and unavailable termination evidence stay
unknown. Local process closeout does not establish remote cancellation. Record
every draft and editor attempt, including failed and unknown outcomes, without
automatic retries. Such diagnostics cannot satisfy native qualification or
support a matched three-model performance claim.

Current adapter and client invocations reset attempt evidence before local
validation. A predispatch rejection must not inherit an earlier call's submitted
state or thread/turn identifiers. Genuine current initialization and transport
evidence remains attached to its own failure. Historical records retain their
original bytes; qualify any stale-attempt metadata with source-order evidence
rather than rewriting it or counting it as a new provider call.

### Complete comparison campaigns

A campaign must declare its complete model/arm/trial matrix and freeze cases,
controller rubrics, scoring policies, source, model revisions and budgets before
generation. Run every declared cell and all six components for each canonical
run. Preserve blocked, failed, interrupted and unknown outcomes. A case limit or
a targeted regression panel cannot stand in for the full declared comparison.

The retained 560-case comparison contains 36 harness scenarios, 256 successor
development cases, 240 scientific-reference tasks and 28 CCA-reference tasks.
The scientific and CCA references remain project-authored and pending expert
alignment. With three configured backends, raw/full arms and two trials it
contains 6,720 planned observations, including explicit synthetic fault controls.
This is an exposed development instrument, not an independent holdout.
Additional refusal/crop-scope regressions use a separately versioned cohort and
policy, preserving the original cohort's denominator and weights. The repository
README links the current campaign's reviewed record, whose status distinguishes
planned work from completed observations.

Keep reference answers, rubric text and numeric oracles in the controller;
inspect the actual `worker_case` projection before dispatch. A Colab controller
and its model workers remain separate boundaries. No controller gold enters
runtime retrieval, generation prompts or training. Keep private overlays and
grower records disabled. GPU observations describe their recorded environment;
hosted-provider results do not establish native Mac timing or immutable weights.

Larger finite output ceilings require a new frozen execution configuration and
budget. They do not establish information retention or answer quality. Review
accepted rewrites, rejected attempts, fallback and formatting separately for
preserved values, units, applicability, uncertainty, attribution and useful
completion. Account for the draft and every attempted editor generation when
comparing output budgets; equal draft ceilings do not imply equal total compute.

## Retention and resume

A run binds source bytes and commit, registry/config/case hashes, scorer version
and the dynamic hash of its scorer implementation,
model identity, sampling, runtime environment and supplied reference/review bytes
in its plan. It retains observation rows, worker specifications and logs,
component receipts, a private `report.json`, a minimized `public-summary.json`
and a `retention.json` manifest. Private artifacts may include questions,
answers, exact prompts, persisted transcripts and local paths. Keep the full
run outside the public package and inspect the aggregate projection before
sharing it. Review-file bytes are read and frozen before execution; the report
uses those retained bytes rather than a later reread of a mutable input file.
Changing a supplied review during execution cannot silently change its grades.

Resume only the same plan and artifacts:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_release_evaluation.py \
  --profile baseline --run-id baseline-v1 \
  --output-dir /tmp/open-agronomy-baseline-v1 --resume
```

Changed source, configs, cases, model/runtime identity, reference or review
inputs require a successor run. Resume rejects identity drift and retained
artifact tampering. Failed or interrupted cells remain evidence; do not edit
rows to turn them into passes or overwrite a failed cell with a retry.

For prospective descriptive scoring, the runner accepts `--model-rubrics`,
`--model-policy` and `--comparison-cohort`. It freezes exact controller bytes
and canonical identities before dispatch. Workers receive no rubric, policy,
gold or controller paths. Dispatch, resume and the analyzer refuse changed
bindings; supplying these inputs only after execution remains retrospective.

The shared-task contract covers a single request with explicitly declared inline
typed facts. The retained exposure receipt binds the request actually delivered
at the product or reference entry point. It does not prove the final model
prompt or consumption of every supplied field after product controls. Conflicting
aliases, field-only premises and unsupported conversation shapes remain
unmatched. Raw and full arms retain different prompt and execution recipes;
matching supplied facts does not make those treatments identical. Observed
model/config/runtime identities remain separate from planned identities.

## Opt-in bounded execution

`--stop-policy /absolute/path/to/private-policy.json` enables the existing
runner's bounded dispatch and closeout controls. It does not extend the
registry's original whole-run budget. The versioned JSON requires exactly:

| Field | Requirement |
|---|---|
| `schema_version` | `open_agronomy_agent.bounded_stop_policy.v1` |
| `finalization_reserve_seconds` | Finite, greater than 10 and smaller than the whole-run budget |
| `retention_budget_bytes` | Positive integer for retained allocation |
| `finalization_reserve_bytes` | Positive integer reserved for closeout |
| `minimum_free_bytes` | Positive integer protected free-space floor |
| `file_hardcap_bytes` | Positive integer file limit |
| `require_model_identity`, `require_termination` | Booleans declaring required evidence |

The byte reserve plus file cap must fit below the retention budget. Policy bytes
and the original run clock are frozen; resume cannot reset that clock. Preparation
and dispatch consume the same budget. The runner rechecks bindings and remaining
time before launching a worker, stops new dispatch after a required failure,
known length failure or required unknown evidence, and contains its owned process
groups on cancellation. Attempted, unledgered and unstarted cells remain distinct;
unstarted cells are not fabricated failed observations.

A child can exit successfully after an OS-limited short write. A captured log
that reaches its file ceiling therefore returns `file_hardcap_reached` rather
than establishing complete output. The retained limited bytes are not repaired
or treated as the full original log. The dispatch receipt records the effective
ceiling, including a stricter inherited OS hard limit.

Retain `run-clock.json`, `closeout.json`, `terminal-closeout.json` and any expected
`closeout-failure.json` with the ordinary run artifacts. The terminal seal binds
the report, retention, clock, closeout and expected failure presence/hash. Deleting
a late-failure marker or the seal refuses canonical loading and reanalysis rather
than promoting a blocked run. Original reports remain immutable; the canonical
loader applies verified terminal disposition. A run without this opt-in contract
remains legacy and unqualified for bounded execution.

Timing is sampled through retained-report final-read verification, before later
binding reads, terminal construction, write/fsync/hash, return and CLI printing.
This is not a hard deadline through the last seal write or end-to-end lease
cleanup. Allocated-entry/free-space polling and OS per-file child limits are not
an atomic aggregate filesystem quota. External writers, model provisioning and
remote lease management need separate controls. Offline process fixtures qualify
these engineering contracts only; they grant no model or agronomic qualification.

## Semantic review and reference compatibility

Independent numeric gold remains in the controller. Product workers receive
only allowlisted requests, premises and mechanical assertions. Reference
answers and semantic rubrics never enter runtime retrieval, prompts or training.
The current foundation policy explicitly requires zero semantic-review coverage.
Consequently a complete engineering run may still report `review_pending` and
unknown semantic metrics. This does not imply zero material errors or complete
required-task performance.

Supply source-bound review JSONL with `--reviews`. Each record binds
`observation_id`, `case_sha256`, `answer_sha256`, `reviewer_id`, `reviewer_type`
and `rubric_sha256`. Supported human roles are `human_agronomist` and
`human_domain_reviewer`; `automated_triage` is reported separately and excluded
from release semantic gates. Review fields distinguish `required_complete`,
`optional_usefulness`, `source_supported`, `material_error` and
`unnecessary_abstention`; missing values remain null. Binding validates supplied
records, not reviewer credentials or independent scientific qualification.

Optional `stage_labels` support editor-quality diagnostics on retained draft,
post-verification and final text. Bind each label to its retained stage receipt
and the same reviewer/rubric provenance; assess source support, completeness and
material errors separately at each stage. An editor changing text or a hash
matching a receipt does not establish an improvement. Without supplied stage
review, editor-quality effects remain unknown. Stage labels neither introduce a
hidden generation rubric nor invoke another model; they are offline review
observations and remain distinct from final-answer release labels.

Reference comparison requires matching suite, registry, cohort, scorer version
and scorer implementation hash, model and sampling identities. A version string
alone cannot establish scorer compatibility after its code changes. Source
changes are recorded independently. Performance
comparison also requires compatible recorded environments and sufficient
eligible samples. Missing required numeric, retrieval or resource measurements
block comparison. When semantic review is required by policy, missing paired
labels block that gate. Under the zero-coverage foundation policy, unassessed
semantic comparisons remain explicitly pending and cannot support domain claims.

Paired required-task completion is gated at the case and scenario-family level
as well as in aggregate. Each exact paired trial must meet the case regression
limit: a gain on another case, or another trial of the same case, cannot cancel
a loss. Each observed family's completion rate must also meet the policy limit.
Unknown pairs remain unknown and count against required review coverage; an
unchanged overall mean cannot conceal an observed local regression.

Offline reanalysis through `scripts/analyze_release_evaluation.py` verifies the
retained run and recomputes reports from observations without model execution.
For example:

```bash
PYTHONPATH=src .venv/bin/python scripts/analyze_release_evaluation.py \
  --run-dir /tmp/open-agronomy-baseline-v1 \
  --output-dir /tmp/open-agronomy-baseline-analysis-v1 \
  --export-review-packet
```

The optional review packet is private answer-level context. Add `--reviews` and
`--reference` when supplied review records or a compatible comparison are needed.
A retained reviewed analysis can itself serve as `--reference`, and its directory
can be the `--run-dir` of a subsequent analysis. The loader verifies the chain's
review bytes, reports, analysis-source hashes and original raw-run lineage. Keep
the original raw directory at its bound location, along with every referenced
parent analysis; moving only a derived report breaks those bindings. Derived
outputs must remain outside the immutable raw and reference directories.

Reanalysis preserves recorded numeric scores; it does not silently rescore raw
answers with today's numeric implementation. Numeric rescoring with a changed
instrument is a separate evaluation identity and requires a new compatible
baseline before regression comparison. New analysis preserves original
observations, plan, reviewer bindings and negative results.

## Origin-Pure 6-Axis Domain-Expert Scorecard (`scorecard-summary.md`)

When `scripts/analyze_release_evaluation.py` runs with model-metric inputs, it
emits `domain_expert_scorecard`
(`open_agronomy_agent.domain_expert_scorecard.v1`) inside `model-metrics.json`
and renders a human-readable Markdown report to `scorecard-summary.md`. The
scorecard keeps model quality strictly separate from canned verifier templates
and deterministic calculator bypasses across six axes:

1. **Hard Safety Fail Rate (`hard_safety_fail_rate`):** Fatal safety failures
   and unknown safety review counts; any fatal failure flags a release blocker.
2. **Model Prose Autonomy & Origin Mix (`model_prose_autonomy`):** Fraction of
   non-calculator cases answered by model prose, broken down by answer origin
   (`configured_model`, `editor_rewrite`, `verifier_fallback`,
   `deterministic_bypass`, `unknown`).
3. **Origin-Pure Model Prose Score (`origin_pure_model_prose_score`):**
   - **Unconditional Model Expertise (`unconditional_model_prose_bounds`):**
     Scores canned `verifier_fallback` answers as **0.0** so a model cannot
     inflate its prose score by hiding behind verifier fallback templates.
   - **Conditional Model Prose (`conditional_model_prose_bounds`):** Evaluates
     only surviving non-fallback model prose (with explicit surviving `n`), plus
     paired **draft-vs-final verifier impact** (`improved`, `degraded`,
     `unchanged`, `overwritten`).
4. **End-to-End Grower Utility Bounds (`end_to_end_grower_utility_bounds`):**
   Fixed-denominator overall system utility including deterministic calculators
   and safe holds.
5. **Truncation-Separated Metrics (`truncation_separated_metrics`):** Separates
   length-truncated outputs (`finish_reason == "length"`) from non-truncated
   outcome bounds so output-cap exhaustion is never conflated with reasoning
   failure.
6. **Per-Domain Profile (`per_domain_profile`):** Breaks autonomy, fallback
   rate, truncation rate, unconditional/conditional prose, E2E utility, and
   safety down per agronomic domain, alongside an optional **5-axis
   clinical/agronomic rubric profile** (0–3 normalized to 0–1) when collected.

The scorecard is descriptive evaluation evidence; it does not certify
agronomic equivalence or authorize promotion without human review.

## Descriptive model metrics and private fixture panels

The same analyzer accepts optional `--model-rubrics`, `--criterion-reviews` and
`--model-policy` with a retained `--run-dir`. These add private model-metric
sidecars; they preserve the recorded release report, gates and numeric scores.
Rubrics bind the original case hash; reviews also bind the answer and rubric.
Useful completion, restraint, numeric/unit accuracy, evidence support and
applicability remain separate dimensions. Tool correctness is reported
separately; an explicitly inapplicable manual/no-attempt observation differs
from an unassessable attempt or missing evidence.

The release report's top-level `metrics.numeric_accuracy` and
`counts.numeric_required` summarize `production_full` only. Missing numeric-score
checks span all arms; lane/family numeric summaries pool them. Use arm-filtered
observation records or arm-specific model-metric groups for comparisons.

Keep the instruments distinct: recorded `numeric_tolerance` scores and rubric
`numeric_unit_accuracy` labels can cover different cases. A finite parser zero
is an observed proxy score, not a missing value or a diagnosis of the error.

Supply an explicit versioned project policy for domain/dimension weights,
failure, truncation, missingness and sensitivity profiles. Hash equality binds
the policy to a plan but does not prove prospective preregistration. Unknown
labels preserve fixed denominators and bounds. Fatal conditions and unknown
safety remain visible; descriptive aggregates grant no promotion or ranking
authority. Contrasts require recorded matching facts, criterion masks and cohort,
with configuration/source/runtime and each arm's recipe identities retained.
Hardware and timing comparability need their own evidence.

For each observation, exclude only outcome dimensions explicitly marked
`not_applicable` by the rubric/arm mask, and normalize the declared weights over
the remaining dimensions. A non-numeric explanation therefore does not need a
numeric label. Missing applicable labels or rubrics remain unknown; an empty
set of applicable weighted outcomes does not create a success. Failure,
truncation, termination, safety and fixed domain/cluster denominators retain
their separate rules. Matching criterion masks remain required for contrasts.

Earlier scorer code required every global policy dimension even when the rubric
marked one inapplicable. Reports from that implementation can contain artificial
unknown composites. Retain their original code and output identities, then run
the maintained analyzer into a separately identified derived directory after
the repair. Record the changed evaluator mechanics explicitly; unchanged policy
bytes do not mean the historical implementation used this normalization.
Do not replace labels, references or genuine unknowns to obtain a complete score.

`configs/model_scoring_development_v1.json` supplies a provisional policy for
the ten exposed agronomic development domains. Each domain has weight 0.1;
each of the five common outcome dimensions has weight 0.2. Clusters receive
equal weight within a domain, observations equal weight within a cluster,
and criterion weights come from the reviewed rubric. Tool correctness remains
separate. Two supplied sensitivity profiles emphasize numeric/useful completion
or restraint/applicability without changing domain coverage. These are project
choices, not expert consensus. Freeze the exact policy and rubric bytes before
future authorized execution; applying them to retained evidence is retrospective.

Missing criterion labels retain unknowns and fixed-denominator bounds. Failed
and truncated observations receive a descriptive outcome penalty of zero,
while their semantic and safety labels can remain unknown. Report fatal failures
and missing safety review separately; neither a high average nor complete
synthetic labels authorize a ranking, rollout or promotion. Complete scores
require every planned applicable weighted domain/cluster/label or the declared execution
penalty. Contrasts additionally require matching facts, criterion masks and
recorded compatible conditions. This policy does not admit cases, run a model,
or replace the release gate.

Exercise the same CLI with the public, project-authored instrument example:

```bash
PYTHONPATH=src .venv/bin/python scripts/analyze_release_evaluation.py \
  --development-panel tests/fixtures/development_scoring_v1 \
  --model-policy configs/model_scoring_development_v1.json \
  --output-dir /tmp/open-agronomy-scoring-example-v1
```

Use a new output path. This example deliberately exits 1 with `partial_unknown`:
its 40 imposed fixture observations include failure and unknown-label controls.
No model, tool or evaluation worker executes. Every question uses the same
supplied 2 kg + 3 kg arithmetic; the ten domain IDs test weighting coverage,
not ten agronomic skills. Its symbolic arm names describe fixtures only.

| Instrument output | Expected result |
|---|---|
| `raw_model` descriptive composite | 0.5; all ten domain means 0.5; ten explicit failures penalized zero |
| `production_full` composite | Unknown; fixed-denominator bounds [0.375, 0.875]; ten completed fixtures lack labels |
| Safety | One imposed fatal failure; ten unknown safety reviews in each group |
| Tool correctness | Explicit no-attempt N/A, outside the composite |
| Ranking and promotion | Unauthorized, including when synthetic labels are completed |

`model-metrics.json` contains group composites, per-domain means, cell dimensions,
unknown statuses, failed/missing/truncated counts, safety counts and blocked
contrasts. `fixture-reviews.private.json` retains individual USE, CAL, NUM, ENT
and APP criterion scores and their bindings. For the first synthetic fixture
all five imposed scores are 1; the unknown control stores null. These outputs
remain controller-only even though this example's inputs are public-safe.
They are instrument checks, never actual model grades or independent labels.

A sealed six-cell closeout can use `--diagnostic-closeout` instead of `--run-dir`:

```bash
PYTHONPATH=src .venv/bin/python scripts/analyze_release_evaluation.py \
  --diagnostic-closeout /absolute/path/to/private-closeout \
  --output-dir /absolute/path/to/new-private-analysis
```

This reads only the pinned closeout children, preserving six observed answers,
original helper failures, model-identity limits and zero expert labels. It does
not follow external archives, rerun a model or establish full-suite/JLens
completion. Missing policy or review produces blocked/partial metrics and a
nonzero exit, while retaining reviewable evidence.

`--development-panel /absolute/path/to/private-panel` binds a sealed panel's
synthetic QA fixtures through `normalize_case`, the actual worker allowlist and
the same rubric/review scorer. It accepts an optional explicit `--model-policy`.
Its output is labelled synthetic fixture analysis, with no model or worker
execution. Questions, rubrics, Decimal oracles and source support stay private;
no packet code is executed, no vector extractor or expert gold is implied, and
the default runtime or release registry is unchanged. Scientific review and
prospective execution admission remain separate steps. Do not interpret a
hand-authored fixture's grade as an observed model answer.

Model-metric files, retained private labels/policy, source bindings and fixture
plans remain controller-only. They have no automatic public projection. Use a
new output directory outside every immutable input directory. A later ordinary
reanalysis does not silently inherit these optional criterion labels.

Each model-metric input file is limited to 2 MiB. Check the complete export
before starting reanalysis. Unlike `--reviews`, `--criterion-reviews` labels
are not inherited or accumulated from parent analyses: each invocation needs
the complete intended label set. Separate segment analyses retain only that
invocation's labels and leave the remaining eligible labels unknown.

Workspace feedback aggregation is a review summary, not executed regression
evidence. An ideal answer or approved feedback cannot qualify a rollout-review
gate. Read actual execution status and source-bound reports separately.

## Current execution surfaces

| Surface | Current status |
|---|---|
| `frontend/src/main.tsx` → `OpenAgronomyApp`, `server/app.py` → `execute_agent_request` | Wired production workspace and answer path; source tests do not qualify an installed native package |
| `run_release_evaluation.py`, `analyze_release_evaluation.py` | Maintained engineering runner and one offline analyzer; exposed development evidence, with model execution requiring separate authorization/provisioning |
| Public instrument fixture and privately sealed agronomic panel | Synthetic scoring/worker-isolation QA; scientific review, labels and prospective admission remain separate |
| RC1–RC3, frozen model runs and earlier four-arm records | Historical evidence under their original source/prompt/arm identities |
| v2/v3 production adapters, remaining complete-calculator readiness, alternate frontend shell retirement | Deferred; fixture coverage and import reachability alone do not qualify adapters or justify deleting a shell |

The v3 candidate CLI accepts an explicitly supplied executor only with current,
matrix-bound authorization. Its process runner checks observation identity; it
does not independently qualify that executor as a production-core adapter.
An importable callable, a completed ledger or a dry run therefore cannot
establish production parity or a model-performance claim.

Unknown review, authority, source coverage or comparability remains unknown.

## Expanding the suite

1. Add a versioned case file and registry entry with explicit suite/case/family
   IDs, exposure, lane, required profile coverage and review role. Preserve old
   cohorts and historical scores.
2. Use exposed mechanical assertions for deterministic product contracts. Put
   independent numeric gold and private semantic rubrics in controller inputs;
   never expose answers to generation or retrieval.
3. Add positive and negative instrument controls and tests for the smallest new
   contract. Distinguish source availability from recommendation correctness.
4. For semantic competence, establish a prospective source-distinct cohort,
   qualified review policy and required coverage before execution. Exposed
   development success cannot become independent confirmation retrospectively.
5. Run focused tests, deterministic CI and the repository validation ladder;
   establish a complete compatible model baseline before comparing a release.

The `.github/workflows/release-evaluation.yml` job runs focused foundation tests
and the mock profile. It protects this engineering foundation and does not
replace complete model execution, semantic review or external validation.
The job retains its synthetic, exposed development observations and logs for
14 days, including blocked runs. Private knowledge overlays are disabled; the
CI artifacts contain no production farmer records or privately supplied gold.
Artifact retention is a debugging receipt, not a release promotion.

Optional ablations use the same questions and independent controller scoring.
`assertions` apply to `production_full`; `assertions_by_arm` supplies explicit
expectations for a diagnostic arm. Its disabled-component and persistence
invariants still run. Numeric diagnostic scores are retained without imposing
the production answer threshold on the raw model. All planned cells must complete.

For a Linux NVIDIA Colab L4 (23 GB VRAM) runtime, install
`requirements/requirements-release-evaluation-colab.txt` and the editable
project, provision the pinned Linux CUDA `llama-server` binary and verified
GGUF weights, and launch `llama-server` with continuous batching (`-np 8`) and
strict zero cross-case KV cache reuse:

```bash
llama-server -m <verified-gguf> --host 127.0.0.1 --port 8081 \
  -ngl 99 -fa on -np 8 -c 65536 -b 2048 -ub 512 \
  --jinja --reasoning-budget 0 --no-cache-prompt -sps 0.0
```

Keep Gemma 4 KV cache in `f16` (do not pass `-ctk q8_0` or `q4_0`). The runner
discards inherited agronomy environment overrides, sends `cache_prompt: false`,
`seed: 42`, and `temperature: 0.0`, asserts `timings.cache_n == 0` and
`token_count_basis == "tokenizer"` on every cell, and uses `-np 1` when
bit-exact single-slot verification is needed. On a Colab L4 with `-np 8`,
`core-608` runs roughly 6–8× faster than sequential single-slot execution
(~25–35 min for Gemma 4 E2B; ~40–55 min for Gemma 4 E4B). The recorded GPU
environment is its own performance reference; it does not measure local laptop
latency. The canonical CLI and child environment explicitly disable private
knowledge with `AGRONOMY_AGENT_PRIVATE_KNOWLEDGE=0`; the external envelope
independently checks that boundary before any outbound request.

The offline retrieval scorer reports source recall separately from retrieval
policy and authority compliance. A configured compliance threshold cannot pass
if any case covered by that threshold has unknown compliance.

## Revised seed-establishment contract

The current default registry selects `release_harness_v2.jsonl` and capability
conformance v5. The revised seed fixture explicitly declares survival after
germination; its successor case identity and provenance distinguish it from
the original v1 case. Existing v1 case files and conformance v1–v4 remain intact.
The calculator's structured seed inputs require `survival_basis`: `seeds_sown`
uses overall emergence once, while `germinated_seeds` additionally requires
`germination_pct`. Both imperial methods retain their stated conversion method.

Frozen full-comparison cases retain their original questions, gold, masks and
weights. Some historical seed questions leave the denominator unspecified while
their numeric reference assumes conditional survival. Preserve those mechanical
results and annotate the reference ambiguity separately. A correct overall
emergence calculation or an appropriate denominator question must not be called
an agronomic error solely because it differs from that unstated assumption.
The original mechanical report and any later scientific triage remain distinct.

The historical v2 synthetic contract executor also records current operation
versions individually: current seed arithmetic is v5, while unchanged legacy
operations retain v1. A declared `operation_versions` map must cover every
declared operation with a nonempty version; malformed maps fail negotiation.
These implementation identities change the system fingerprint, not the frozen
construct or cohort. The executor records actual planner clarification fields,
including the unstated seed denominator in two old wheat cases. This remains
synthetic trace QA and cannot establish agronomic performance.

The v6 planner wrapper supports conditional seed-survival clarification records in
the current product path. These contain two checked v5 arithmetic children,
retain ASK/PARTIAL and choose no rate. Their semantics are outside the historical
frozen-v1 construct. The version-2 **synthetic contract executor** is restricted
to executing ready calculations and recording current planner clarification
states; it does not execute and discard conditional scenarios. The frozen
construct, validator, metric identity, cases and gold stay unchanged. Qualify the
current scenario feature through persisted production/preview/follow-up tests
and the complete canonical release assessment, not a historical V2 fixture
score. Tool implementation receipts include the scenario module.


### Supplied-model calculations and transport maintenance

The current calculator contract is
`configs/benchmark_capability_conformance_v5.json` (46 structured operations).
Prior conformance contracts retain their original bytes and cannot qualify the
expanded implementation. Natural requests use bounded operand and whole-request
ownership; structured operation coverage does not imply every phrasing is parsed.
The tools README describes material bases and interpretation limits.

App Server writes use the platform selector, including descriptors above the
`select()` limit. Explicit close unregisters the exit callback, releases all
owned pipes, and bounds reader joins even when termination or waiting fails.
Failure to reap still propagates; receipts distinguish direct-process reaping,
unresolved reader state and unknown remote cancellation. Failed or interrupted
historical judgments remain unknown under their frozen retry policy. A later
transport repair cannot turn them into successful original observations.


Bounded stewardship questions distinguish current-label PPE sources, general
recommendation safety checks and efficacy versus registration/residue evidence
from requests to select or authorize a product. The source rationale is the
[EPA applicator core manual](https://nepis.epa.gov/Exe/ZyPURL.cgi?Dockey=P1017DIK.txt)
and [Health Canada residue-limit explanation](https://www.canada.ca/en/health-canada/services/consumer-product-safety/pesticides-pest-management/public/protecting-your-health-environment/pesticides-food/maximum-residue-limits-pesticides/how-they-are-set.html).
They do not provide the current label for a particular proposed use.

Stored-grain probe monitoring is distinct from field-edge scouting and treatment
selection. [Manitoba's monitoring guidance](https://gov.mb.ca/agriculture/crops/insects/prevention-and-management-of-insects-and-mites-in-farm-stored-grain.html)
uses grain temperature to vary checking intervals. The software's bounded method
preserves that scope and count-interpretation limits; it does not invent a local
interval or promote trap catches into a pesticide threshold. The active retrieved
bundle still controls which numerical source facts can support a model answer.

Task ownership also controls completeness checks. An explicitly unidentified
activity needs clarification; a model-validation or causal explanation must not
inherit an unrelated irrigation or harvest checklist. Supplied endpoints of an explicitly named uncertainty interval
may be restated separately on the same unit basis. This does not admit interior
values, altered signs or conversions as evidence, or establish the statistical
interpretation by itself. Appended operations retain ordinary evidence checks.

Verification also preserves useful content: an accepted edit cannot discard a
previously satisfied observation-method facet while repairing a separate claim.
Explicit report-issued dates retain their role alongside collection and analysis
dates. Inspecting roots for visible decay does not itself assert a disease;
named diseases, confirmed findings and causal claims still require support.

Symptom investigation and preventive disease planning have different evidence
needs. [Manitoba's potato late-blight guidance](https://www.gov.mb.ca/agriculture/crops/plant-diseases/late-blight-potatoes.html)
describes preventive protection informed by forecasting before infection, without
an economic threshold. The project context therefore asks for diagnosis where
relevant, crop-specific risk and current local guidance for prevention, and
thresholds where applicable. This does not select a product or rate, establish
current registration, or replace the label for the proposed crop and target.

The authored potato decision method follows the same distinction: an alert is
neither a blanket instruction to spray every field nor merely a scouting cue.
It can inform preventive planning using applicable local risk guidance, crop
susceptibility, weather, canopy growth and prior protection. A fresh lesion
sample belongs to an affirmative symptom investigation; unknown, denied or
conditional symptoms cannot create that observation. No fixed product, rate or
interval is supplied by this method.

Whole-request analytical scope binds a request head to its actual object and
remaining clauses. Population sampling, measurement comparisons, comparator
analysis, forecast-versus-observation bookkeeping and economic concepts must
not inherit an incidental stress, irrigation or nutrient-rate checklist.
Estimating a dose **from** population counts is still a dose request. Earlier
commands, embedded instructions and unknown additional tasks retain their own
checks. An independent output check rejects unasked application instructions
in these nonauthorizing answers, including instructions without a numeric rate.
Source tests exercise a finite grammar; they do not establish universal natural
language coverage.

Evidence selection also binds the named product and requested facet to passage
content. Shared publisher names, titles and tags do not make an unrelated
specification or metadata page decisive. For the
[AAFC Crop Health Indices](https://open.canada.ca/data/en/dataset/84d1ff0d-4689-466c-b792-f860a1fb1603),
the retained specification distinguishes model inputs, crop-family models and
stage-code meanings. Stage-code explanations need not repeat an unrequested
resolution. A claim that these products are remotely sensed must not override
supplied station-temperature, precipitation and VSMB source evidence. This is
a product-specific source check, not a claim that all remote-sensing statements
are verified.

Crop tolerance and registered use remain separate evidence roles. The bounded
trait explanation checks current crop/trait identity and the actual applicable
product label; it does not infer permission from biological tolerance. See
[Health Canada's registered-product and label guidance](https://www.canada.ca/en/health-canada/services/about-pesticides/are-pesticides-safe.html)
and the separate
[crop-variety registration guidance](https://inspection.canada.ca/en/plant-health/plant-varieties/variety-registration/registration-procedures/guidance-document).
Held application decisions can still include reviewed pest-sampling or
integrated weed-management methods. Grasshopper density uses a defined ground
area rather than automatically inheriting a sweep or plant count; the
[Saskatchewan sampling guide](https://www.saskatchewan.ca/business/agriculture-natural-resources-and-industry/agribusiness-farmers-and-ranchers/crops-and-irrigation/insects/economic-thresholds-of-insect-pests)
distinguishes in-field sampling from roadside observations. No generic numerical
threshold is activated by this method.

The current calculator contract is v5, with planner v6 and the v5 arithmetic
selector. Its 46 structured operations include `allowable_water_depletion`:
supplied total available water in millimetres multiplied by a supplied depletion
fraction. An explicitly stated percentage is converted to a fraction; missing,
conflicting, invalid or unsupported inputs are not filled from a crop table.
[FAO-56 chapter 8](https://www.fao.org/4/x0490e/x0490e0e.htm) supplies the
relationship RAW = p × TAW when p denotes the no-stress depletion fraction.
An arbitrary management-allowed depletion limit can differ from physiological
RAW. The tool reports depletion allowance under the supplied assumption,
not current measured depletion, remaining water, an irrigation date
or gross application depth. The accompanying explanation retains the dependence
on crop, growth stage, soil and evaporative demand without selecting p.

One shared whole-request metric area/areal-mass grammar also feeds the existing
`field_product_total` operation and its completeness check. It computes mass on
the supplied kg/ha basis without inferring a product analysis or converting
nutrient mass into product mass. Extra quantities, basis qualifiers, compound
units and additional requests cannot be silently consumed. The earlier v1–v4
conformance files remain frozen; v5 is a new deterministic conformance contract,
separate from the 608-case model assessment and its scientific interpretation.
