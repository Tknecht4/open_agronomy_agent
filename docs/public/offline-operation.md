# Offline operation

Offline mode is an explicit operating condition, not an assumption that every online fact has been cached.

## Available without internet

- downloaded GGUF model weights (and optional `--mmproj` vision projector) served by the backend-managed local `llama-server` sidecar (or an already-running local OpenAI-compatible server via `AGRONOMY_LLM_BASE_URL`);
- policy-admitted BM25F corpus (`1,306` startup chunks across 59 admitted sources) and governed knowledge graphs (SoilWise + Canadian seed);
- deterministic routing, evidence packaging and calculation;
- local SQLite field/session history, answer traces, and `.zip` workspace backup/restore;
- app-managed offline Spatial Data Packs (`prairie-dss-v1`, `field-location-v1`, `canada-context-boundaries-v1`) installed from the UI or CLI;
- governed static snapshots whose provider, date and resolution remain visible.

## Blocked or limited offline

- current weather and forecasts;
- current pesticide registration and label text;
- live regulation or program eligibility;
- uncached public-data queries;
- claims that a regional map or historical statistic describes the present field.

An unavailable external adapter returns `blocked_offline` before a network request. The answer must state the missing live evidence and avoid manufacturing a current value.

## Spatial Data Packs

The clone contains the source/profile contracts and installer, not large generated SQLite/RTree databases. Supported app-managed profiles include `prairie-dss-v1` (AAFC Detailed Soil Survey layers for Alberta, Saskatchewan, and Manitoba), `field-location-v1` (one-click offline administrative location confirmation for Canadian provinces/municipalities, Alberta municipal districts, and U.S. states/counties), and `canada-context-boundaries-v1`.

Install, verify, and remove packs directly from **Data management → Map data packs** in the workspace UI into the platform app-data directory (`~/Library/Application Support/Open Agronomy/spatial-packs/` on macOS, `%LOCALAPPDATA%\Open Agronomy\spatial-packs\` on Windows, or `~/.local/share/open-agronomy/spatial-packs/` on Linux), or follow the CLI procedure in [compact offline data setup](operations/offline-data-setup.md). No application startup, readiness check, or RAG validation initiates a download automatically. The installer validates hashes, lineage, SQLite/RTree integrity, and fixed application-path intersections before promoting a pack.

Passing those gates validates packaging and application-path operation. It does not prove that a mapped component occurs at a point or convert historical survey attributes into current field truth.

## Field-LAN mode

Build the frontend, provision an operator-controlled TLS certificate for the LAN host, and launch with `--field-lan`. The launcher requires HTTPS, validates the certificate identity, generates a one-time pairing token, disables development authentication, and blocks public network adapters.

The grower remains responsible for device access, backups, and deletion/export of local field records. Secrets, traces, model caches, user databases, and private knowledge overlays are ignored by Git and excluded from the public repository checkpoint.
