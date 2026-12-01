# Repository map

Open Agronomy Agent has one supported product path and several deliberately
separate research/evaluation paths.

## From question to answer

1. `server/app.py` validates the HTTP request and product configuration.
2. `server/services/chat_service.py` creates a typed execution request.
3. `router.py` and `decision_contract.py` classify the question, consequence,
   evidence obligations, and retrieval query.
4. `capability_planner.py` and `tool_planner.py` select registered guards,
   calculators, and deterministic capabilities.
5. `agent.py`, `agno_runtime/`, and `context_packer.py` load admitted evidence
   and construct the bounded model input.
6. `answerability.py`, `answer_verifier.py`, `answer_safety.py`, and
   `high_consequence.py` control unsupported claims and regulated actions.
7. `answer_renderer.py` and `execution_core.py` produce the answer, lineage,
   and ordered 17-stage receipts.
8. `server/storage/` persists the turn and trace.

The React cockpit lives in `frontend/src/`. Deterministic agronomy operations
live in `agronomic_calculations.py`, `local_tools.py`, and `tools/`.

## Evaluation surfaces

| Surface | Use | Limitation |
|---|---|---|
| Historical four-arm runner | Retained model/regression comparisons | Uses the legacy text-agent evaluator, not the complete persisted product topology |
| Production execution rehearsal | Cockpit-core parity and 17-stage trace QA | Claim-ineligible and normally deterministic/mock |
| V3 candidate matrix | Frozen cohort, arm, process, timeout, and ledger identity | Real executor/authority and independent review remain separate gates |
| Release evaluation foundation | Versioned component checks and persisted product scenarios through `execute_agent_request` | Mock CI and exposed regression cases establish engineering contracts; native inference and independent semantic review require their own evidence |

Use the [release evaluation operator guide](../operations/release-evaluation.md) for `run_release_evaluation.py`, validated plans, retention, and matched gates.

The frozen September 26 two-Gemma assessment of commit `d43ade7` is exposed
development evidence, not a measurement of the present checkout. Its strongest
small-model improvements came from deterministic calculations, selective holds,
clarifications, field context, and trace-complete guards. High verifier fallback
dependence and Gemma 4 full-system repeatability remained open at that checkpoint.

## Where things belong

| Path | Contents |
|---|---|
| `src/agronomy_agent/` | Reusable domain and runtime implementation |
| `src/agronomy_agent/server/` | Application, services, settings, storage |
| `scripts/` | Thin operator/build/audit entry points |
| `configs/` | Active, candidate, template, and frozen contracts |
| `data/` | Governed sources, derivatives, manifests, snapshots, evaluation sets |
| `tests/` | Deterministic contract/regression tests |
| `docs/public/` | Supported public documentation site |
| `docs/reviews/` | Dated review records and public-safe evidence |

## Local-private infrastructure and training boundaries

The product runtime is strictly local-private: application state lives in local
SQLite (`server/storage/`), attachments and caches live under a
permission-restricted local artifact root, full workspace backups use verified
`.zip` archives (`server/services/workspace_backup_service.py`), and managed
`llama-server` binaries, GGUF models, and offline Spatial Data Packs live under
the platform app-data directory (`<app_data_dir>/bin/llama-server/`, `models/`,
`spatial-packs/`). Any legacy hosted-backend environment variables fail closed
so an operator cannot accidentally expect remote persistence.

`src/agronomy_agent/training/` is offline maintainer tooling, not part of the
answer path. No current Canadian source is admitted for model training;
retrieval or redistribution permission must never be treated as training
authorization.

For a more detailed maintainer map, see
[maintainer architecture](https://github.com/Tknecht4/open_agronomy_agent/blob/main/docs/public/developer/maintainer-architecture.md).
