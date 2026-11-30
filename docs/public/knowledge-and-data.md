# Knowledge and data governance

The runtime knowledge base is selected by an explicit policy manifest and an operator-selected RAG configuration. Presence on disk is not admission.

## Active clone-contained offline corpus

`configs/rag.yaml` selects the stable `offline-agronomy` profile. Its direct
startup corpus comprises **1,306 clean, source-exact chunks** across five
hash-admitted shards (`1,304` rows in `data/derived/rag/offline_agronomy/active/`
plus `2` rows in `data/derived/rag/offline_agronomy/ask_science/v1/`), built
from **59 admitted Canadian raw sources** (including 39 newly ingested verified
`OGLA`, `OpenMB`, and `OGL-Canada` publications plus 27 clean `OGL-Ontario` crop
table rows) alongside project safety/context records. The legacy 1,783-stub
SoilWise text shard was retired so SoilWise operates cleanly as a governed
knowledge graph rather than low-signal text stubs. Every record carries a
raw/source-record hash, locator, jurisdiction, rights, policy, and
quality-ledger fields. It is a deterministic derived release, not an archive of
raw documents or a training dataset.

The active store manifest, source receipt, duplicate-cluster receipt, and
quality ledger are required evidence. A row that cannot be rebuilt with a
source-exact locator is excluded from this active profile rather than admitted
under a historical exception.

A separate nine-card `production_foundations/v1` release is a non-active candidate. Its
text is project-authored synthesis linked to seven inspected U.S. and Canadian
source snapshots by URL and hash. The external source bytes are not shipped,
and these cards are **context only**: their formulas support explanation of
user-supplied scenarios, not a current price, field rate, or legal decision.
The source registry records rights and currency limits for each publisher.
The candidate has a hash-bound RAG config and policy for reproducible local
tests, but `runtime_profiles.json` does not select it for product answers.

The former `curated_canada/v1` through `v4` development payloads are not
active runtime inputs. Frozen receipt material and Git history preserve their
milestones. `configs/rag_governed_runtime_v1.yaml` and
`configs/rag_final_mvp.yaml` remain only as frozen RC1/RC2 identity inputs; they
are not selectable and may reference historical payloads intentionally absent
from a current public checkout.

## Active governed runtime composition

`configs/rag.yaml` composes **five direct, explicitly hash-admitted corpus
shards (1,306 startup rows)** and **two governed knowledge graphs totaling
1,882 nodes and 4,101 typed edges**. `configs/runtime_profiles.json` is the
product-selection registry; adding a YAML file does not activate it.

| Artifact | Size | Runtime role | Boundary |
|---|---:|---|---|
| Canadian source-exact evidence (`active/shards/canadian_*`) | 1,262 rows | 1,201 `context_only`; 61 `requires_live_authority` across 59 admitted sources (including 27 clean `OGL-Ontario` crop table rows) | Canadian evidence remains bounded by source date and current-authority controls |
| Project policy (`active/shards/project_*`) | 42 rows | 36 `context_only`; 6 `decisive` project safety rows | Project-authored synthesis/policy, not independent agronomic evidence |
| Ask Science summaries (`ask_science/v1`) | 2 rows | `context_only` | Ontario hybrid-corn historical economics and historical Daymet V4 estimates; no current rate, label, forecast or field-measurement authority |
| SoilWise KG (`soilwise.soil_health`) | 1,784 nodes; 3,915 edges | `vocabulary_hint` (CC BY 4.0, 87.3% connected; legacy text stubs retired) | Soil-health concepts and typed relations wired into BM25F query expansion; not a soil test |
| Canadian seed KG (`open_agronomy.curated_seed`) | 98 nodes; 186 edges | `vocabulary_hint` (Apache-2.0) | Curated Canadian agronomy vocabulary and boundary hints wired into BM25F query expansion |
| U.S. NRCS ESD full pack (`us_nrcs/`) | 218,258 rows | Explicit U.S./NRCS/MLRA requests only (`context_only`) | Source-exact U.S. analogue context; never Canadian decisive authority |

The two Ask Science summaries are admitted by
`data/manifests/ask_science_context_admission_v2.json`, which binds the source
review, attribution, text and release hashes, and applicability limits. It
retains the original v1 decision by hash and records the separately approved
PR60 publication; it does not admit the inactive chapter candidate.
The original candidate registry, seed and nonselectable test profile retain
their provenance. The other 18 knowledge cards and all 30 exposed scenario
candidates remain outside this admission; raw papers and scenarios do not enter
runtime retrieval or training. Retrieval checks do not establish answer-quality
improvement or independent holdout performance.

The master source-coverage receipt records source-declared crop, topic, and
jurisdiction applicability. This is routing metadata, not proof of a field
condition. The Manitoba canola-insect companion retains five source-reviewed
semantic records with a source-specific OpenMB review, but the active release
does not include them in its shards. They are unavailable to default retrieval;
product tables and third-party material remain excluded. Source-registry
permission, discovery or a file on disk does not make content model-visible.

The NASS QuickStats snapshot is not a RAG corpus. It is a typed, dated static
tool snapshot with its own manifest and freshness boundary. It must not be
described as live data or as Canadian evidence.

## U.S. analogue pack and retrieval baseline

For Canadian questions, the active profile prioritizes applicable Canadian
material; ranking does not establish authority. It also includes 218,258
hash-bound historical USDA NRCS records in 51
deterministic JSONL shards (each capped at 16 MiB). The full U.S. pack is
**not** loaded into ordinary Canadian startup retrieval: it is verified and
opened on demand only for an explicit U.S./NRCS request that names an MLRA
identifier. This keeps bounded shard loading available without crowding Canadian
evidence or silently changing Canadian authority.

The U.S. release carries a deterministic exact-token BM25 statistics index.
The index stores document lengths and per-shard document frequencies, not a
second copy of source text; policy selects the relevant shard before source
JSONL is opened.

Every successor U.S. row has a raw-source hash, portable archive path, source
URL, extraction recipe, chunk index, exact text hash, duplicate disposition,
jurisdiction, rights status, and `context_only` policy. For Canadian questions,
it is labelled U.S. analogue context and cannot establish a Canadian label,
law, rate, threshold, calibration, or field condition. Raw archive and spatial
bytes remain separate hash-bound optional packs.

The active local retriever (`agno_runtime/local_index.py`) is a pure-Python
**BM25F + bigram lexical index** coupled upstream to knowledge-graph query
expansion (`KnowledgeGraph.expand_query` wired in
`agno_runtime/knowledge_factory.py`). It weights title, topic, crop,
jurisdiction, and body fields separately and expands domain terminology from the
rebuilt SoilWise KG and curated Canadian seed KG before ranking. The `hybrid`
value under `agno.knowledge.search_type` in `configs/rag.yaml` is a retained
configuration compatibility label; **the current local runtime executes pure
lexical BM25F + KG expansion and does not run dense vector embeddings or an
Agno vector database**. The fixed retrieval baseline is evaluated by a
source-grounded suite before any dense or reranking profile can be promoted.
The repository records its protocol in
`configs/offline_corpus_retrieval_preregistration.json`, its result in
`data/manifests/offline_corpus_retrieval_evaluation.json`, and its primary-source
methods review in `docs/reviews/offline-corpus-retrieval-methods-20260819.md`.

The measured baseline is locator- and authority-compliant, but it is not a
claim that a more complex retriever improves performance. Promotion requires a
frozen held-out comparison and zero authority, jurisdiction, privacy, duplicate,
or source-locator violations.

See [offline data setup](operations/offline-data-setup.md) for validation and
external-map preparation.

### Canadian jurisdiction coverage

The active 1,306-row startup corpus is not provincially balanced. Row-level
jurisdiction counts across the five startup shards are:

| Jurisdiction | Rows | Practical interpretation |
|---|---:|---|
| Alberta (`OGLA`) | 732 | Strongest Prairie depth, but publications remain context-only and require current local calibration for rates or thresholds |
| Manitoba (`OpenMB`) | 383 | Broad soil-fertility, crop-management, and pest-scouting coverage, still bounded by date, method, and current-authority checks |
| Canada / federal (`OGL-Canada`, plus 1 trilateral record) | 113 | Cross-provincial and federal context; not a substitute for provincial recommendations |
| Ontario (`OGL-Ontario` / StatCan + 1 Ask Science card) | 28 | Clean structured crop production tables and Ontario corn economics context; not field-level rates |
| Saskatchewan | 8 | Detailed-soil-survey specification context; still thin on province-specific applied crop guidance |
| Project context / safety policy (`not_jurisdiction_specific`) | 42 | Project-authored operational boundaries and decisive safety rules |

The rebuilt SoilWise KG (1,784 nodes / 3,915 typed edges, 87.3% connected) and
Canadian seed KG (98 nodes / 186 edges) enrich query expansion across all
provinces, but they do not repair provincial applied-guidance gaps (such as
Saskatchewan) and must not be presented as if they do. The interface therefore
treats regional mapping as a prior and asks for current local guidance before
locally calibrated decisions.

Every admitted runtime row carries source and lineage fields. The active policy
records the byte hash, evidence tier, rights status, admission reason, and
runtime role for every configured corpus.

The historical maintainer-only retention receipt remains evidence for the
former compact-NRCS profile; it is not a gate for this active profile. The
current gate is the active-store source receipt plus the successor quality audit,
which bind every runtime row to source-exact locator, rights, jurisdiction,
policy, and quality fields. Passing either receipt is necessary but never
sufficient for deletion: deletion requires a separate path- and hash-specific
approval manifest.

## Why processed material can be absent from runtime

Processing proves that bytes can be extracted; it does not prove that they should influence an answer or be redistributed. The following remain excluded before index construction:

- forum posts without redistribution permission or verified authorship;
- OCR/document expansions whose item-level licence snapshot or lineage is incomplete;
- copied certification competency objectives;
- answer-gap and benchmark-shaped synthesis that could leak evaluation targets;
- discovered or historical source material not admitted by the active master policy.

Ontario Publication 811 is the material exception inside the historical Canadian builds: its extracted rows remain quarantined while the original source bytes and rights-review record are preserved. Those historical files must not be removed until that separate receipt is bound into an explicitly approved archive or deletion plan.

The exclusion is intentional and auditable. Quarantined byte files are not required in a portable release even when their identifiers remain in the policy.

## Exam and benchmark questions

Evaluation data is not agronomic knowledge. `cca_aligned_eval.jsonl` and `cca_local_style_eval.jsonl` contain 28 project-authored questions based on topic coverage; they are neither copied certification questions nor evidence sources. The frozen 241-case internal suite and held-out AgroQA diagnostic are kept in a separate evaluation partition and never configured as RAG corpora.

## Geospatial data

Regional soil and crop layers are useful for locating priors, not for replacing soil sampling or grower records. Large generated SQLite indexes and raw downloads are excluded from Git. The `prairie-dss-v1` external pack consolidates only Alberta, Saskatchewan, and Manitoba Detailed Soil Survey SQLite/RTree layers. Its pack and install receipts bind every database and derivation manifest by hash; a runtime probe checks installed-layer discovery and fixed offline field intersections in all three provinces. It is installed post-clone, never inferred from repository files.

The Saskatchewan DSS integration preserves all 67,166 source map polygons and their component tables. Source geometries are repaired before simplification, simplification occurs in EPSG:3347 metres rather than geographic degrees, and the build fails if aggregate area changes by more than 0.01%. The layer remains a historical 1:100,000 mapped prior. It cannot establish a point soil, current nutrient supply, salinity, compaction, drainage performance, crop suitability, or a rate.

The 2025 national 100 m Soil Landscape Grids of Canada are tracked as a candidate, not an installed authority layer. The federal record describes the product as under evaluation and review. Promotion therefore requires cropland tiling/size measurements, uncertainty handling, province-edge and northern-coverage tests, and a demonstrated retrieval or decision-quality benefit over the survey layers. Boundary, ecoregion, SLC, AESD/Census, and university-extension candidates are separately fail-closed in the source-admission queue until source bytes, rights, identifiers, and compactness tests are reviewed.

## Admission checklist

A source is eligible only after confirming item-level reuse rights, exact source URL, publisher, retrieval date, byte hash, language, jurisdiction, currency/review date, extraction lineage, evidence role, field-action boundary, and a reproducible build. High-consequence regulatory or label content should ordinarily require live authority even if a local copy exists.
