# Offline data setup

The offline package has two intentionally separate layers:

1. The clone contains the active hash-bound Canadian evidence and the full U.S.
   NRCS analogue pack. Neither needs a post-clone download.
2. The optional Prairie map layer is prepared in a user-managed state directory. It contains only the Alberta, Saskatchewan, and Manitoba Detailed Soil Survey (DSS) sources; large gridded products are not part of this setup.

Neither layer turns mapped or regional context into a current field observation, soil test, diagnosis, crop-suitability finding, or management-rate authority.

Geospatial source-catalog status describes catalogue review or external-profile
installability only. It is not proof that bytes are bundled in a public clone.
Installed map bytes are established only by the selected profile manifest,
install receipt, and passing profile validator.

## Verify the clone-contained knowledge store

The Canadian master component is an immutable, policy-segregated document
release. It is a bounded corpus, not a claim of even Canadian applied-guidance
coverage or current field truth. The active profile is always selected through
`configs/rag.yaml`, not by pointing a service at a historical component path.

From the repository root, verify the generated store before selecting it:

```bash
PYTHONPATH=src .venv/bin/python scripts/audit_runtime_corpus.py
```

Select the stable product runtime for a native launch:

```bash
export AGRONOMY_AGENT_RAG_CONFIG=configs/rag.yaml
```

The stable runtime composes **1,306 clean startup chunks** (59 admitted
Canadian sources + project seed/boundary corpora + 2 Ask Science summaries)
with the rebuilt **SoilWise KG** (`1,784` nodes / `3,915` typed edges, 87.3%
connected) and **Canadian seed KG** (`98` nodes / `186` edges) wired upstream
into BM25F query expansion, plus the on-demand source-exact U.S. NRCS analogue
pack. The legacy SoilWise text stub shard is retired. The U.S. shards open only
for an explicit U.S./NRCS MLRA or ecological-site request and remain
context-only. They cannot establish Canadian labels, law, rates, thresholds,
calibration, diagnosis, or field conditions. Every corpus and graph is
explicitly hash-bound. `configs/runtime_profiles.json` is the active/default
registry; merely adding a config file cannot select it.

The generated profile-local
`profiles/canada-offline-master/rag.yaml` is available for an explicit
Canadian-document-only operator workflow. It declares no graph paths and does
not silently inherit the composite runtime. It is not the product default.
Changing the process environment does not alter a running service; restart the
API after setting it.

## Prepare the optional Spatial Data Packs (UI or CLI)

In the local browser cockpit, **Data management → Map data packs** (`#sources?tab=packs`, also reachable from **Map & layers**) can install, verify, and remove app-managed offline Spatial Data Packs (`prairie-dss-v1`, `field-location-v1`, and `canada-context-boundaries-v1`) directly under your platform app-data directory:

- **macOS:** `~/Library/Application Support/Open Agronomy/spatial-packs/`
- **Windows:** `%LOCALAPPDATA%\Open Agronomy\spatial-packs\`
- **Linux:** `~/.local/share/open-agronomy/spatial-packs/`

You can override the root with `AGRONOMY_AGENT_APP_DATA_DIR` / `--app-data-dir`, and explicit `AGRONOMY_AGENT_SPATIAL_PACK_ROOT` or `AGRONOMY_AGENT_FIELD_LOCATION_PACK_ROOT` overrides take precedence over managed packs when set.

For CLI or scripted setup, choose an empty or dedicated state directory **outside** the Git checkout. The installer has no network side effect unless `--download` is present. Begin with a dry run:

```bash
PYTHONPATH=src .venv/bin/python scripts/setup_offline_data.py \
  --profile prairie-dss-v1 \
  --data-root /absolute/path/to/open-agronomy-state \
  --download --build --verify --dry-run
```

The profile pins the exact official AB, SK, and MB DSS archive bytes, source-registry entries, and the output location. It requires at least 1.5 GB free space. The real one-time setup is the same command without `--dry-run`:

```bash
PYTHONPATH=src .venv/bin/python scripts/setup_offline_data.py \
  --profile prairie-dss-v1 \
  --data-root /absolute/path/to/open-agronomy-state \
  --download --build --verify
```

After the Prairie pack passes validation and its offline probes, the installer
deletes the pinned downloads, intermediate SQLite databases, and duplicate
derivation manifests. It keeps the runtime pack, source lineage, and a
checksum-bound cleanup receipt in the state directory. A repeat full setup
can verify and reuse the existing pack without fetching the archives again.
Use `--retain-raw` for a build that needs to keep its inputs and intermediate
copies. A build without `--verify` retains those files until a verified cleanup.

For a Prairie pack previously installed with its inputs retained, run:

```bash
PYTHONPATH=src .venv/bin/python scripts/setup_offline_data.py \
  --profile prairie-dss-v1 \
  --data-root /absolute/path/to/open-agronomy-state \
  --verify --cleanup
```

Cleanup checks the downloads against the source pins and the intermediate
copies against the verified pack before deleting. A mismatched or linked
asset stops cleanup so it can be inspected.

After a successful setup, point the application at the exact generated pack:

```bash
export AGRONOMY_AGENT_SPATIAL_PACK_ROOT=/absolute/path/to/open-agronomy-state/spatial-pack/prairie-dss-v1

PYTHONPATH=src .venv/bin/python scripts/verify_prairie_spatial_pack.py \
  --pack-root "$AGRONOMY_AGENT_SPATIAL_PACK_ROOT" \
  --profile prairie-dss-v1
```

The verifier checks the flat pack's hashes, SQLite/RTree integrity, source/derived lineage, and three fixed offline application-path probes. It is evidence of package and map-query integrity, not confirmation of soil conditions at those sample locations.

## Administrative field location

The field dossier looks up saved geometry locally using the `field-location-v1`
pack. Install and configure it using [field location and imagery setup](local-browser-setup.md#field-location-and-imagery).
It operates independently of the soil pack and covers Canadian provinces and
municipalities, Alberta municipal districts, and U.S. states and counties.

The installer pins source bytes and lineage. A publisher denial or browser
challenge is an installation failure. Preserve the receipt and existing source
pins. The older `canada-context-boundaries-v1` profile supplies province and
territory context only.

## Record offline readiness

Build a runtime manifest for the exact selected RAG profile, then validate the clone, local model cache, and—when installed—the external DSS pack without making a network request:

```bash
PYTHONPATH=src .venv/bin/python scripts/build_edge_runtime_manifest.py \
  --rag-config configs/rag.yaml \
  --output /absolute/path/to/open-agronomy-state/runtime-manifest.json

PYTHONPATH=src .venv/bin/python scripts/prepare_offline_runtime.py \
  --runtime-manifest /absolute/path/to/open-agronomy-state/runtime-manifest.json \
  --model-config configs/model.yaml \
  --rag-config configs/rag.yaml \
  --spatial-pack-root "$AGRONOMY_AGENT_SPATIAL_PACK_ROOT" \
  --spatial-profile prairie-dss-v1 \
  --require-ready
```

For a RAG-only clone, omit the three spatial arguments. The receipt then records that map queries will return `not_installed`; it does not pretend a national map is available. A passing receipt proves local file presence and hash consistency. Record a separate cold launch with external connectivity disabled before making an operational offline claim.

## Deliberate exclusions and future intake

The following remain uninstalled by default and cannot be used as hidden fallbacks: national 100 m soil grids, crop/DEM rasters, province/ecoregion boundary packs, SLC vector data, AESD/Census context tables, and university/extension material. The metadata-only [Canadian source-admission queue](canada-offline-source-admission.md) records inspected candidates, source identities, regional uses, and rights gates. It authorizes no download, RAG admission, redistribution, runtime lookup, or fine-tuning.

To add a future document source, update its source record and reviewed
companion, produce a source-aware input shard, and build a new immutable corpus
component. Advance `configs/rag.yaml` and the active registry only after corpus,
rights, hash, and retrieval tests pass. Do not create competing core/extended
masters or edit a released shard, receipt, or pinned source byte in place.

For an already admitted, rights-cleared document source, stage extraction outside the
checkout with the source-aware shard mode. It produces one canonical JSONL file and
one hash-bound receipt per source, plus an index only when every requested source
succeeds; it never creates a combined corpus in this mode:

```bash
PYTHONPATH=src .venv/bin/python scripts/ingest_document_sources.py \
  --manifest data/manifests/canada_agronomy_sources.json \
  --source-id <admitted-source-id> \
  --use-case distributable_bundle \
  --output-mode source-shards \
  --raw-dir /absolute/path/to/intake/raw \
  --shard-dir /absolute/path/to/intake/shards \
  --receipt-dir /absolute/path/to/intake/receipts
```

That staging output is evidence for a separate curated-store release build; it does
not itself admit a source to runtime retrieval, a portable bundle, or a training
dataset. Start with `--dry-run` to inspect selection without downloading anything.
