# Local browser setup

## Prerequisites

- **Supported platforms:**
  - **Apple Silicon Mac** (Metal acceleration; 16 GB unified memory recommended for E2B/E4B).
  - **Windows x64** (Vulkan default for Intel Iris Xe/Arc and AMD Radeon iGPU/dGPU, CUDA for NVIDIA GPUs when detected, or CPU fallback via `-ngl 0`).
  - **Linux x64** (NVIDIA CUDA or CPU fallback).
- Python 3.11 or 3.12.
- Node 24 LTS.
- At least several additional GiB of disk for GGUF model weights, the pinned `llama-server` binary, dependencies, local indexes, optional Spatial Data Packs, and runtime state.

## Install

Clone the repository, then install from its root:

```bash
git clone https://github.com/Tknecht4/open_agronomy_agent.git
cd open_agronomy_agent
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .

cd frontend
npm ci
cd ..
```

## Launch (one command, managed `llama-server` sidecar)

```bash
PYTHONPATH=src .venv/bin/python scripts/run_cockpit.py \
  --host 127.0.0.1 \
  --port 8000 \
  --frontend \
  --frontend-port 5173 \
  --model-config configs/model.yaml
```

Open `http://127.0.0.1:5173`.

You do **not** need to start a separate inference server. The FastAPI backend automatically spawns, health-checks (`/health`, `/props`), swaps models on, and tears down a private localhost `llama-server` child process bound to `127.0.0.1:<ephemeral-port>` with a per-launch random `--api-key`. Zero orphan processes remain on shutdown (POSIX process-group teardown on macOS/Linux; Win32 Job Object `KILL_ON_JOB_CLOSE` on Windows).

### Provision or select a model

On the connected local runtime, open **Questions → Model settings** after launch and click the download button beside **Gemma 4 E2B** (~3 GB Q4 GGUF) or **Gemma 4 E4B** (~5 GB Q4 GGUF). The backend installs and SHA-256-verifies both the pinned `llama-server` release binary and the GGUF weights inside your platform app-data directory:

- **macOS:** `~/Library/Application Support/Open Agronomy/` (`bin/llama-server/`, `models/`, `spatial-packs/`)
- **Windows:** `%LOCALAPPDATA%\Open Agronomy\` (`bin\llama-server\`, `models\`, `spatial-packs\`)
- **Linux:** `~/.local/share/open-agronomy/` (`bin/llama-server/`, `models/`, `spatial-packs/`)

To provision the default model from a terminal instead:

```bash
PYTHONPATH=src .venv/bin/python scripts/download_model.py \
  --model-config configs/model.yaml
```

**Additional model options:**

- **Drop-in GGUF models & future vision (`--mmproj`):** Place additional `.gguf` weights in `<app_data_dir>/models/` (beyond Gemma 4 E2B/E4B). `llama-server` runs with `--jinja` (no hardcoded Gemma prompt template) and discovers context capacity and optional `--mmproj` vision support dynamically via `GET /props`.
- **External OpenAI-compatible servers (Ollama / LM Studio):** Set `AGRONOMY_LLM_BASE_URL` (for example, `http://127.0.0.1:11434/v1` for Ollama or `http://127.0.0.1:1234/v1` for LM Studio) before launching. When set, the backend spawns **zero** `llama-server` sidecar and connects directly to your server.
- **KV cache & Gemma 4 MTP drafting policy:** Interactive cockpit sessions use `llama-server` prefix KV caching (`cache_prompt: true`) with `f16` KV cache (Gemma 4 shares KV across layers, so `f16` avoids quality and decode regressions from quantized KV). For pinned Gemma 4 E2B/E4B models, single-slot interactive mode also activates the verified ~57 MiB Multi-Token Prediction (MTP) drafter (`-md <path> --spec-type draft-mtp --spec-draft-n-max 3`) automatically when downloaded and `--mmproj` is not loaded (degrading cleanly to vanilla if absent or if `--no-mtp-draft` was passed to `scripts/download_model.py`). Evaluation runs disable prompt caching strictly (`--no-cache-prompt -sps 0.0` and `cache_prompt: false`, verifying `timings.cache_n == 0` per cell) and keep MTP drafting disabled by default unless explicitly opted in with `--mtp-draft`.

## Verify UI and API separately

```bash
curl --fail --silent http://127.0.0.1:8000/api/health | python -m json.tool
curl --fail --silent --output /dev/null http://127.0.0.1:5173/
```

The API JSON must include `"status": "ok"`; this proves application health/configuration, not successful model generation or public-provider availability. Ask one low-risk question (which streams tokens live over SSE) and inspect its inline **Sources & checks** trace before treating the answer path as exercised.

## Stop

Press **Ctrl+C** in the launch terminal. The FastAPI shutdown hook terminates the managed `llama-server` child process automatically. Verify the backend and Vite listeners are gone:

```bash
# macOS / Linux
lsof -nP -iTCP:8000 -iTCP:5173 -sTCP:LISTEN
```

On Windows, check with `netstat -ano | findstr ":8000 :5173"`. If a development process remains, inspect the reported PID/command and terminate that exact process. Do not use a broad process-name kill that could stop unrelated work.

## Troubleshooting

- **Model setup required:** open **Questions → Model settings** and click the download button beside a pinned GGUF profile (or set `AGRONOMY_LLM_BASE_URL` for an external server). After SHA-256 verification, select the model and send your question.
- **Page loads but questions fail:** check `/api/health` and the API listener independently.
- **Port occupied:** inspect `lsof` / `netstat` output and stop the owning development process or choose different ports.
- **Adapter blocked:** check network mode, credential/provider readiness, and source timestamp. Do not substitute a stale/current-looking value.
- **Prairie soil or offline location layer unavailable:** install directly from **Data management → Map data packs** or follow [compact offline data setup](offline-data-setup.md), or continue with the reported `not_installed` boundary.

## Workspace backup and restore

Open **Privacy → Workspace backup & restore** to download a verified `.zip` archive of your local SQLite database and field artifacts (**Download backup (.zip)**) or restore an existing archive (**Restore from backup (.zip)**, which validates hashes before asking for confirmation).

## Field location and imagery

For offline administrative location confirmation (`field-location-v1`) and Prairie Detailed Soil Survey maps (`prairie-dss-v1`), the easiest path is **Data management → Map data packs** in the browser UI, which installs and verifies packs directly under `<app_data_dir>/spatial-packs/` (`~/Library/Application Support/Open Agronomy/spatial-packs/` on macOS, `%LOCALAPPDATA%\Open Agronomy\spatial-packs\` on Windows, or `~/.local/share/open-agronomy/spatial-packs/` on Linux).

For CLI setup or to enable the optional isolated satellite imagery worker (`requirements/requirements-geospatial.txt`), set up a private directory outside the checkout:

```bash
FIELD_SERVICES="$HOME/Library/Application Support/OpenAgronomyAgent/field-services"
.venv/bin/python -m pip install -r requirements/requirements-geospatial.txt
PYTHONPATH=src .venv/bin/python scripts/setup_offline_data.py \
  --profile field-location-v1 --data-root "$FIELD_SERVICES" \
  --download --build --verify
python3.12 -m venv "$FIELD_SERVICES/imagery"
"$FIELD_SERVICES/imagery/bin/python" -m pip install -r requirements/requirements-geospatial.txt
PYTHONPATH=src .venv/bin/python scripts/run_cockpit.py \
  --frontend --field-services-root "$FIELD_SERVICES"
```

Pass `--app-data-dir` (or `AGRONOMY_AGENT_APP_DATA_DIR`) for a custom app-data directory, or `--field-services-root` for a custom field-services root. Set `AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT`, `AGRONOMY_AGENT_SPATIAL_PACK_ROOT`, `AGRONOMY_AGENT_IMAGERY_PYTHON`, or `AGRONOMY_AGENT_IMAGERY_CACHE_ROOT` to override individual locations. See [compact offline data setup](offline-data-setup.md) for CLI pack verification.

In **Imagery**, choose **Analyze** to search Sentinel-2 and Landsat and calculate NDVI and NDMI. Select a chart point to load its index on the field map or choose **Preview image** for true color. Preview and analysis use a private cache. Check the worker setup from the Imagery pane when controls are unavailable.
