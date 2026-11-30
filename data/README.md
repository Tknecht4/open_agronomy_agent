# Data layout and authority

## Purpose and status

`data/` separates small source material, governed derivatives, manifests, snapshots, evaluation sets, and ignored raw/private artifacts. Location conveys workflow role; manifests and runtime policy convey authority. A file being committed or locally present does not make it admissible evidence.

## Layout

| Directory | Role | Runtime authority |
|---|---|---|
| `seed/` | Small project-authored corpora/graphs and boundaries | Only when admitted by active policy/config |
| `derived/rag/` | Reproducible retrieval and graph derivatives | Only policy-admitted rows/artifacts |
| `derived/geo_layers/` | Checked-in derivation manifests; large indexes ignored | Optional mapped priors when separately installed and verified |
| `snapshots/` | Governed static provider snapshots | Dated context, never silently current |
| `manifests/` | Source, rights, retention, policy, and evaluation lineage | Governance records; see `manifests/README.md` |
| `eval/` | Internal and explicitly separated external evaluation material | Never runtime retrieval or training evidence |
| `raw/` | Ignored source bytes with narrow lineage exceptions | Not automatically redistributable or admissible |

## Active offline corpus

Project software is source-available under PolyForm Noncommercial 1.0.0.
Each dataset, graph, and checksum-bound release keeps its recorded licence;
non-commercial and share-alike conditions are not replaced by the software
licence. Previously excluded sources stay excluded. See
[Licensing and permitted use](../docs/public/licensing.md) and
[third-party notices](../THIRD_PARTY_NOTICES.md).

The active clone-contained document corpus is
`data/derived/rag/offline_agronomy/active/`. It contains **1,304 source-exact
rows** in policy-segregated shards (`1,306` startup chunks total including the
2 admitted rows in `ask_science/v1/`), built from **59 admitted raw Canadian
sources** (including 39 newly ingested verified `OGLA`, `OpenMB`, and
`OGL-Canada` publications plus 27 clean `OGL-Ontario` crop table rows) alongside
project safety/context rows. The legacy 1,783-stub SoilWise text shard was
retired so SoilWise operates cleanly as a governed knowledge graph
(`1,784` nodes / `3,915` typed edges, 87.3% connected) alongside the expanded
Canadian seed graph (`98` nodes / `186` edges), both wired upstream into BM25F
query expansion. The store manifest, source receipt, duplicate-cluster receipt,
quality ledger, and shard hashes form one immutable release unit.

The current project context is generated from
`data/seed/agronomy_rag_corpus_v2.jsonl`. The original
`agronomy_rag_corpus.jsonl` remains byte-frozen for historical benchmark and
policy checks. The v2 project-authored wording distinguishes symptom diagnosis
from risk-based preventive disease planning; it adds no external evidence or
decisive authority. Both full builds and project-only refreshes use the v2 seed.

Canadian PDF records are reconstructed from raw page text with exact spans;
Ontario workbook records retain structured table coordinates. Seed and boundary
records preserve exact source-record locators, and governed knowledge graphs
carry checksum-bound manifests. Source receipts bind raw/source-record hashes,
rights, jurisdiction, extraction methods, and use limits.

The former `curated_canada/v1` through `v4` development stores are no longer
current payload directories. Their milestones survive in compact profile
manifests, review records, and Git history rather than as competing runtime
copies. Frozen evidence never activates a profile.
The Manitoba canola-insect companion retains five source-reviewed semantic
records and a source-specific OpenMB review in the source registry. It is absent
from the active release's shards and is not available to default retrieval.
Product tables and third-party material remain excluded. A registry permission
or a retained companion does not activate content.

The full `offline_agronomy/us_nrcs/` pack contains 218,258 U.S. NRCS records in
51 bounded JSONL shards plus persisted exact-token BM25 statistics. It is loaded
only for an explicit MLRA-scoped U.S. analogue request and cannot establish
Canadian decisive authority. Community and spatial archive candidates remain
outside runtime until source-specific review.

Explicit requests accept publisher-style identifiers such as `MLRA 63B` or
`MLRA 1`, normalized to archive keys `063B` and `001X`. Selection filters
records inside each shared shard by the requested MLRA. Unknown identifiers
return no NRCS documents without loading the full archive. These records keep
their historical snapshot, source hashes and context-only authority.

The separately built `offline_agronomy/production_foundations/v1/` candidate adds
nine project-authored, source-linked cards on crop-establishment arithmetic,
thermal time, nutrient planning, enterprise budgets, and farm finance. Its
seed file and external-source snapshot hashes are retained separately. The
card text is context-only and must not be mistaken for a publisher's verbatim
document, a current price, or a locally calibrated recommendation. Its one
shard is admitted only by the nonselectable candidate RAG profile and policy;
the active product profile does not load it. The source snapshots are not part
of the public package.

To add documents, update the source receipt and extraction adapter, rebuild the
stable active store, then advance `configs/rag.yaml` and
`configs/runtime_profiles.json` only after validation, policy generation,
licensing checks, and tests pass.

## Inputs and outputs

Ingestion begins with source bytes plus publisher, URL, retrieval time, rights, jurisdiction, and checksum. It produces content-addressed derivatives and manifests. Runtime loaders then apply corpus policy before indexing. Evaluation builders consume their own partition and produce ignored run artifacts plus deliberately curated public summaries.

The checked-in Benchmark v2 suite is project-authored and has been exposed and
used for deterministic behavior tuning. It is now an internal development
regression suite, not an untouched evaluation. Its exposure amendment records
that lineage; a freshly authored untouched v3 is required for future
evaluation. V2 has no model-backed outcome evidence, independent agronomist
approval, or real-user validation lane.

## Invariants

- Preserve source identity and exact-byte lineage.
- Separate observation, derivative/model output, and interpretation.
- Record rights per item; processing success does not grant redistribution or runtime admission.
- Never train on or retrieve from held-out evaluation answers.
- Maps/statistics are regional priors, not measurements at a field.
- Private overlays, farmer records, raw answers, and generated indexes remain outside public Git/site scope.
- Deletion requires explicit path/hash authority; a derived copy does not automatically authorize source deletion.

## Add a source or derivative

1. Record the source, retrieval time, rights, jurisdiction, currency, and byte hash.
2. Use an existing ingestion/build script or add a deterministic one.
3. Emit row/artifact lineage and validate counts/hashes.
4. Assign evidence role and limitations in the relevant manifest.
5. Explicitly admit or quarantine it in runtime policy.
6. Add corpus, rights, retrieval, and leakage tests.

Do not edit generated/public derivatives by hand when a source registry or build script owns them.

## Validation

```bash
PYTHONPATH=src .venv/bin/python scripts/audit_runtime_corpus.py
PYTHONPATH=src .venv/bin/python scripts/audit_offline_corpus_successor_quality.py --fail-on-gap
PYTHONPATH=src .venv/bin/python scripts/evaluate_offline_corpus_retrieval.py
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_corpus_governance.py
```

`audit_source_retention.py` remains a historical compact-NRCS retention tool;
run it only against its named legacy profile and mounted maintainer archive.
Some archival audits require maintainer-only raw bytes and will report
unavailable in a curated public checkout. That is not the same as pass or fail.

## Failure modes

Missing rights, missing hashes, unresolved jurisdiction, stale authority, evaluation leakage, row-count drift, malformed geometry, absent optional packs, and policy exclusion must remain explicit. Unknown is not approval.
