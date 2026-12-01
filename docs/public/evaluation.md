# Evaluation contract

Open Agronomy Agent separates product checks from evaluation claims. A passing
test, retrieval trace, or benchmark receipt does not establish agronomist
equivalence, field-outcome validity, or a grower recommendation.

The [release evaluation operator guide](operations/release-evaluation.md) is
the canonical procedure for the versioned foundation runner, persisted
product scenarios, native baselines, retained evidence, and matched gates.
Engineering completion and semantic review are separate outcomes.

## Current product evaluation

The canonical evaluation entry points are `scripts/run_release_evaluation.py`
and `scripts/analyze_release_evaluation.py`.

- **Default release registry (`configs/release_evaluation_v1.json`):** 292
  scenarios (36 harness scenarios and 256 successor-development cases), with
  `production_full` as its default arm.
- **Core Agronomy Cohort (`configs/release_evaluation_core_608_v1.json`):** the
  608-case cohort (560 original cases + 48 refusal and crop-scope regressions)
  used for matched raw-model vs. full-system comparisons across pinned Gemma 4
  E2B and E4B GGUF profiles (`configs/model.yaml`,
  `configs/model_gemma4_e4b.yaml`).
- **`--final-suite` deduplication (`final_evaluation.py`):** validates the
  complete prepared catalog (`configs/final_evaluation_suite_v1.json`) and
  optionally deduplicates repeated question texts across suites via
  `--deduplicate-questions` while preserving per-suite coverage receipts.
- **Origin-Pure 6-Axis Scorecard (`domain_expert_scorecard`, `scorecard-summary.md`):**
  rendered by `scripts/analyze_release_evaluation.py` alongside `model-metrics.json`.
  It separates (1) **Hard Safety Fail Rate** (release blocker), (2) **Model
  Prose Autonomy & Origin Mix** (`configured_model` / `editor_rewrite` /
  `verifier_fallback` / `deterministic_bypass` / `unknown`), (3) **Origin-Pure
  Model Prose Score** (unconditional Model Expertise zeroing canned verifier
  fallbacks vs. conditional score on surviving prose, plus draft-vs-final
  verifier impact), (4) **End-to-End Grower Utility Bounds**, (5)
  **Truncation-Separated Metrics**, and (6) **Per-Domain Profiles** (plus an
  optional 5-axis clinical/agronomic rubric profile).
- **Batched Colab L4 execution (`llama-server -np 8`):** runs local GGUF
  models with strict `--no-cache-prompt -sps 0.0` (asserting
  `timings.cache_n == 0` per cell) and continuous batching for fast full-cohort
  turnaround.

A retained baseline and a changed candidate keep their separate source and
backend identities; an unfinished candidate cannot inherit results from its
predecessor. Historical November MLX/hosted campaigns (including `ea615e4`)
retain their original runtime identities and are not directly interchangeable
with post-migration `llama-server` GGUF runs.

Product scenarios use `execute_agent_request` with persisted field and
conversation state. The raw arm is an ablation and does not receive fabricated
product-stage receipts. In five conversation scenarios, the campaign's hosted
controls bind the first turn only. Unsupported follow-up dispatches remain
interface failures or unknown coverage; they do not establish model refusal
or multi-turn inability. Controller-only cases, references, rubrics and scoring
policies remain outside runtime retrieval and training; workers receive only
the admitted task inputs. A completed collection, a valid retained report and
an answer-quality judgment are separate observations.

Read results by cohort, model, arm, criterion and domain, retaining failed
executions and unknown labels in their denominators. Report useful completion,
restraint, numeric and unit accuracy, source support, applicability and tool
correctness separately before interpreting an aggregate.
Any weighted aggregate describes this exposed set under declared project
weights; it cannot clear a fatal error or missing safety review.

Native Colab GPU and hosted-service timing and identity scopes differ; a
configured hosted model name does not identify immutable weights. This exposed development suite
supports regression analysis and advisory answer review, not a general model
ranking or field validation. See the
[operator guide](operations/release-evaluation.md) for execution and retention
requirements.

## Historical Canadian development instrument

The historical Canadian development benchmark is `open_agronomy_canadian_performance_v1`:
241 project-authored Canadian field questions. It is a development instrument,
not a certification exam or a representative sample of agronomy work.

`open_agronomy_successor_development` is the separate 256-case regression
suite for the active source-exact corpus. It retains the 241 exposed
project-authored cases and adds U.S. NRCS MLRA retrieval probes, an Ontario
structured-table control, and community/jurisdiction boundary controls. It is
exposed and non-claim-eligible: it detects source-trace, authority-boundary,
and orchestration regressions rather than unbiased model performance.

### Frozen historical arms

| Arm | Input and behavior |
|---|---|
| `raw_model` | User question only; no kernel, retrieval, verifier, or post-processing |
| `baseline` | Shared kernel and answer contract; no retrieval or verifier |
| `kernel_field_context` | Kernel plus the structured crop, region, jurisdiction, and management context used by the full arm |
| `agronomic_rag` | Kernel plus governed retrieval, evidence intervention, and configured validation |

The primary matched contrast is raw model versus the governed system.
Intermediate arms localize changes to added instruction, field context, or
knowledge/evidence bundles; they do not isolate individual component effects.

## Historical harness measurements

- Canadian decision-quality cases retain reference points, material-error
  boundaries, and field context for independent review.
- Sixteen arithmetic cases have structured reference values, units, and numeric
  tolerances.
- Source identity, retrieval, evidence, tool, language, and route traces are
  interface capabilities, not answer-quality scores.
- The runner records exact messages, context packets, outputs, scores, and
  identities in a private local SQLite database. That database is not a public
  source artifact.

Lexical-contract diagnostics are reported only where their contract is defined;
they are not agronomic accuracy. Automated semantic judges are advisory triage
only and cannot substitute for blinded, calibrated agronomist review. There is
no validated composite of agronomic competence from this historical instrument.

## Retrieval and corpus checks

The source-grounded retrieval suite is run separately from model generation.
It checks expected-source Recall@1/3/7, nDCG@7, source-locator validity,
jurisdiction/authority compliance, duplicate leakage, table fidelity, latency,
and reproducibility. Exact BM25 is the fixed baseline; hybrid, dense, or
reranking changes require a separately frozen held-out comparison and zero
authority, jurisdiction, privacy, or source-locator violations.

The active U.S. NRCS pack is evaluated as explicit U.S. analogue context. It
may explain a U.S. MLRA/ecological-site comparison but cannot establish a
Canadian label, law, rate, threshold, calibration, diagnosis, or field
condition. A public Canadian table can be interpreted with its source and
coordinates; it is not field truth or a prescription.

Run the current corpus checks from the repository root:

```bash
PYTHONPATH=src .venv/bin/python scripts/audit_runtime_corpus.py
PYTHONPATH=src .venv/bin/python scripts/audit_offline_corpus_successor_quality.py --fail-on-gap
PYTHONPATH=src .venv/bin/python scripts/evaluate_offline_corpus_retrieval.py \
  --config configs/rag.yaml
```

The September 2026 non-active production and farm-business candidate has a separate
[13-question exposed development comparison](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/production-foundations-benchmark-20260927.md)
and an 18-question typed-calculation follow-up. The corpus-only comparison did
not qualify the candidate for active retrieval. The later improvement is largely
from typed calculation and appears with the original active RAG profile too;
the answer and negative-control receipts are retained in the review artifact.
These known-source questions and nonblinded judgments are not a fresh
competence or field-outcome evaluation.

A later [source-distinct transfer audit](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/production-foundations-efficacy-audit-20260927.md)
used a pinned local model, blinded grading, ten qualitative transfer questions
and four boundary controls. The candidate gained no complete answers and added
two materially misleading responses. An experimental business-topic selector
helped the exposed development set but reduced relevant-card delivery on a
separately frozen confirmation set, so it was reverted. The cards remain
non-active; partial claim coverage and raw retrieval reachability do not
qualify them for activation.

## Historical benchmark reproducibility

The runner binds suite hash, interface contract, arm contract, executable source
snapshot, model profile, and RAG artifact identities. A partial run resumes only
when those substantive identities match. Canonical comparison arms must share
one implementation hash; a changed answer-affecting configuration requires a
new benchmark identity.

Each model-by-trial invocation also records trial ID, sample index, generation,
verification, case-order and judge seeds, cache/process policy, ordered-case
digest, observation IDs, and matched-arm keys. A completed trial is never
silently rerun. The current retention workflow requires a verified,
content-addressed private bundle before an invocation is marked complete. It
excludes only the `.eval_run.lock` coordination file and rejects symlinks and
other non-regular inputs.

## Historical checkpoints and development suites

The [September 28 residual-repair checkpoint](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/residual-polish-checkpoint-20260928.md)
uses the product execution path for 24 exposed cases, two models and two source
versions: 96 observations in one matched session. The accepted map-identity
repair removes one final material error per model with no completion or refusal
gain. Final rubric completion remains 8/24 for Gemma E2B and 6/24 for Qwen 27B;
completion with supported source review is 7/24 and 6/24 respectively. The
earlier broad verifier bypass introduced an unsupported action and was rejected.
Fixed ordering, one trial, unresolved source claims and an explicit draft-stage
judge conflict limit interpretation. Calculator shorthand is covered separately
by deterministic and app checks; this model cohort does not exercise it.

A subsequent [case and stage audit](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/reviews/conversation-integrity-and-learning-loop-20260928.md)
separates overextended completion criteria from actual task-resolution,
retrieval and verification failures. Its selected-case minimum-obligation
sensitivity is post hoc and leaves the frozen scores above unchanged. The
resulting conversation-integrity repairs are mechanical checks, not a new
model-quality result. Future experiments must separate required completion,
optional usefulness, source support and introduced errors.

Benchmark outputs are evidence packages, not product documentation. The public
packages preserve their contracts, measurements, limits, and regeneration
instructions without converting an exposed development result into a product
claim:

- [RC3 development checkpoint](development-benchmark-rc3-20260815/README.md):
  completed 241-case Canadian development matrix; frozen and non-claim-eligible.
- [RC1 evidence package](final-benchmark-20260812/README.md): historical
  development evidence; its advisory judge measurements do not evaluate the
  current runtime.

The [frozen September 26 two-Gemma Colab assessment](two-gemma-colab-assessment-20260926.md)
is a separate successor execution of the same exposed 241-case development
instrument against commit `d43ade7`. It covers Gemma 3 270M and Gemma 4 E2B,
three trials, and all four arms. It supports QA/QC of that evaluated system,
not the present checkout, and does not recover holdout status or provide
semantic answer-quality adjudication.

The former Benchmark v2 fixture is likewise an exposed internal regression
suite. Its deterministic executor and metric contracts support implementation
testing, but its cases are not untouched evaluation data.

## Claim boundary

The internal suites contain no proven real-user cohort, independent agronomist
adjudication, representative product/service sample, or field-outcome
validation. Live adapters, multi-turn diagnosis, and executable field geometry
must be evaluated separately. Do not make population-level, professional-exam,
field-performance, or agronomist-equivalence claims from these fixtures.

Future claim-bearing work requires an independently authored and reviewed,
untouched cohort; a sealed cohort commitment; predeclared reporting; and,
where semantic judging is used, a human-calibrated judge record that passes its
order-, length-, and candidate-sensitivity checks.

## Public v3 competence candidate

The repair round adds a separate `open_agronomy_v3_competence_candidate`
instrument. It pins all 800 rows of the public Apache-2.0 AI71 AgriLLM
evaluation set and a deterministic 72-case exposed Canadian regional
projection (60 English, 12 French). Every external row is retained with an
explicit disposition; geography is recorded only when it appears literally in
the question. Exact duplicate auditing covers existing repository evaluation
questions, while model-pretraining exposure remains unknown.

This instrument can compare exact-set reference agreement and production-path
behavior for the pinned Gemma 4 profile. It is not the private sealed v3
holdout, does not satisfy independent authorship/review, and cannot establish
current authority, field validity, agronomist equivalence, or population
generalization. Build its verified inputs into ignored local outputs with:

```bash
PYTHONPATH=src .venv/bin/python scripts/prepare_v3_competence_candidate.py --download
```
