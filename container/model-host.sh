#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -f "$ROOT_DIR/container/.env" ]; then
  set -a
  . "$ROOT_DIR/container/.env"
  set +a
fi
if [ -n "${AGRONOMY_AGENT_MODEL_STATE_DIR:-}" ]; then
  STATE_DIR=$AGRONOMY_AGENT_MODEL_STATE_DIR
elif [ "$(uname -s)" = "Darwin" ]; then
  STATE_DIR="$HOME/Library/Application Support/OpenAgronomyAgent/model-host"
else
  STATE_DIR="$ROOT_DIR/.container-state/model-host"
fi
MODEL_ID=${AGRONOMY_AGENT_MODEL_ID:-gemma-4-e2b-it}
MODEL_CONFIG=${AGRONOMY_AGENT_MODEL_CONFIG:-configs/model.yaml}
MODEL_REVISION=${AGRONOMY_AGENT_MODEL_REVISION:-}
case "$MODEL_CONFIG" in
  /*) MODEL_CONFIG_PATH=$MODEL_CONFIG ;;
  *) MODEL_CONFIG_PATH="$ROOT_DIR/$MODEL_CONFIG" ;;
esac
MODEL_HOST=${AGRONOMY_AGENT_MODEL_BIND:-127.0.0.1}
if [ "$MODEL_HOST" = "0.0.0.0" ]; then
  MODEL_PROBE_HOST=127.0.0.1
else
  MODEL_PROBE_HOST=$MODEL_HOST
fi
MODEL_PORT=${AGRONOMY_AGENT_MODEL_PORT:-8081}
CONTEXT_SIZE=${AGRONOMY_AGENT_MODEL_CONTEXT_SIZE:-8192}
N_GPU_LAYERS=${AGRONOMY_AGENT_MODEL_N_GPU_LAYERS:-99}
PARALLEL_SLOTS=${AGRONOMY_AGENT_MODEL_PARALLEL_SLOTS:-1}
PROMPT_CACHE_ENABLED=${AGRONOMY_AGENT_MODEL_PROMPT_CACHE_ENABLED:-true}
DEFER_READINESS=${AGRONOMY_AGENT_MODEL_DEFER_READINESS:-false}
PID_FILE="$STATE_DIR/model-host.pid"
CONFIG_FILE="$STATE_DIR/model-host.config"
IDENTITY_FILE="$STATE_DIR/model-host.identity.json"
LOG_FILE="$STATE_DIR/logs/model-host.log"
PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
SCREEN_NAME=${AGRONOMY_AGENT_MODEL_SCREEN_NAME:-open-agronomy-model-host}

mkdir -p "$STATE_DIR/logs"

# Adopt the PID from releases that stored model-host control files inside the
# default application profile. This is a one-time, non-destructive migration.
if [ "$(uname -s)" = "Darwin" ]; then
  LEGACY_STATE_DIR="$HOME/Library/Application Support/OpenAgronomyAgent/state"
else
  LEGACY_STATE_DIR="$ROOT_DIR/.container-state"
fi
if [ ! -f "$PID_FILE" ] && [ -f "$LEGACY_STATE_DIR/model-host.pid" ]; then
  legacy_pid=$(cat "$LEGACY_STATE_DIR/model-host.pid")
  if kill -0 "$legacy_pid" 2>/dev/null; then
    printf '%s\n' "$legacy_pid" >"$PID_FILE"
  fi
fi

uses_screen() {
  [ "$(uname -s)" = "Darwin" ] && command -v screen >/dev/null 2>&1
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

service_pid() {
  cat "$PID_FILE"
}

resolve_runtime_paths() {
  if [ ! -x "$PYTHON_BIN" ]; then
    printf 'Python virtualenv is missing at %s. Create .venv and install requirements.txt first.\n' "$PYTHON_BIN" >&2
    return 1
  fi
  LLAMA_SERVER_BIN=$(
    PYTHONPATH="$ROOT_DIR/src" "$PYTHON_BIN" -c \
      'from agronomy_agent.inference import resolve_llama_server_binary; print(resolve_llama_server_binary().path)'
  ) || {
    printf 'Verified llama-server binary is missing. Run scripts/download_model.py first.\n' >&2
    return 1
  }
  GGUF_PATH=$(
    PYTHONPATH="$ROOT_DIR/src" "$PYTHON_BIN" -c \
      'import sys; from agronomy_agent.model_assets import resolve_catalog_or_dropin_model; rev = sys.argv[2] or None; print(resolve_catalog_or_dropin_model(sys.argv[1], revision=rev).gguf_path)' \
      "$MODEL_ID" "$MODEL_REVISION"
  ) || {
    printf 'Verified GGUF model is missing for %s. Run scripts/download_model.py first.\n' "$MODEL_ID" >&2
    return 1
  }
}

expected_configuration() {
  printf '%s\n' \
    "backend=llama-server" \
    "model_id=$MODEL_ID" \
    "model_config=$MODEL_CONFIG" \
    "model_revision=$MODEL_REVISION" \
    "parametric_adaptation=base_only" \
    "bind=$MODEL_HOST" \
    "port=$MODEL_PORT" \
    "context_size=$CONTEXT_SIZE" \
    "n_gpu_layers=$N_GPU_LAYERS" \
    "parallel_slots=$PARALLEL_SLOTS" \
    "prompt_cache_enabled=$PROMPT_CACHE_ENABLED"
}

configuration_matches() {
  [ -f "$CONFIG_FILE" ] \
    && [ -f "$IDENTITY_FILE" ] \
    && [ "$(cat "$CONFIG_FILE")" = "$(expected_configuration)" ]
}

record_configuration() {
  expected_configuration >"$CONFIG_FILE"
}

record_identity() {
  server_command=$1
  set -- \
    "$PYTHON_BIN" "$ROOT_DIR/scripts/write_model_host_identity.py" \
    --output "$IDENTITY_FILE" \
    --model-config "$MODEL_CONFIG_PATH" \
    --model-id "$MODEL_ID" \
    --gguf-path "$GGUF_PATH" \
    --binary-path "$LLAMA_SERVER_BIN" \
    --process-id "$(service_pid)" \
    --bind "$MODEL_HOST" \
    --port "$MODEL_PORT" \
    --server-command "$server_command"
  if [ -n "$MODEL_REVISION" ]; then
    set -- "$@" --model-revision "$MODEL_REVISION"
  fi
  PYTHONPATH="$ROOT_DIR/src" "$@" >/dev/null
}

wait_ready() {
  attempt=0
  while [ "$attempt" -lt 180 ]; do
    if curl --silent --fail --max-time 2 \
      "http://${MODEL_PROBE_HOST}:${MODEL_PORT}/health" >/dev/null 2>&1; then
      break
    fi
    if ! is_running; then
      printf 'Host llama-server exited before readiness. See %s\n' "$LOG_FILE" >&2
      tail -n 40 "$LOG_FILE" >&2 || true
      return 1
    fi
    attempt=$((attempt + 1))
    sleep 1
  done
  if [ "$attempt" -ge 180 ]; then
    printf 'Timed out waiting for host llama-server /health. See %s\n' "$LOG_FILE" >&2
    return 1
  fi
  printf 'Verifying host llama-server completion at http://%s:%s/v1...\n' "$MODEL_PROBE_HOST" "$MODEL_PORT"
  if ! curl --silent --fail --max-time 180 \
    --header 'Content-Type: application/json' \
    --data "{\"model\":\"$MODEL_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply only READY.\"}],\"max_tokens\":8,\"temperature\":0,\"stream\":false}" \
    "http://${MODEL_PROBE_HOST}:${MODEL_PORT}/v1/chat/completions" >/dev/null; then
    printf 'Host llama-server warm-up failed. See %s\n' "$LOG_FILE" >&2
    tail -n 40 "$LOG_FILE" >&2 || true
    return 1
  fi
  printf 'Host llama-server ready at http://%s:%s/v1\n' "$MODEL_PROBE_HOST" "$MODEL_PORT"
}

start_server() {
  resolve_runtime_paths
  if is_running; then
    if configuration_matches; then
      printf 'Host llama-server already running with PID %s using bind %s.\n' "$(service_pid)" "$MODEL_HOST"
      if [ "$DEFER_READINESS" = "true" ]; then
        return
      fi
      wait_ready
      return
    fi
    printf 'Host llama-server configuration changed; restarting for bind %s.\n' "$MODEL_HOST"
    stop_server
  fi
  rm -f "$PID_FILE"
  rm -f "$LOG_FILE"
  set -- "$LLAMA_SERVER_BIN" \
    -m "$GGUF_PATH" \
    --host "$MODEL_HOST" \
    --port "$MODEL_PORT" \
    --jinja \
    -fa on \
    --reasoning-budget 0 \
    --reasoning-format deepseek \
    -c "$CONTEXT_SIZE" \
    -ngl "$N_GPU_LAYERS" \
    -np "$PARALLEL_SLOTS"
  if [ "$PROMPT_CACHE_ENABLED" = "false" ] || [ "$PROMPT_CACHE_ENABLED" = "0" ]; then
    set -- "$@" --no-cache-prompt -sps 0.0
  else
    set -- "$@" --cache-reuse 256
  fi
  SERVER_COMMAND=$*
  : >"$LOG_FILE"
  if uses_screen; then
    screen -S "$SCREEN_NAME" -X quit >/dev/null 2>&1 || true
    screen -dmS "$SCREEN_NAME" /bin/sh -c \
      'pid_file=$1; log_file=$2; shift 2; echo $$ >"$pid_file"; exec "$@" >>"$log_file" 2>&1' \
      sh "$PID_FILE" "$LOG_FILE" "$@"
    attempt=0
    while ! is_running && [ "$attempt" -lt 10 ]; do
      attempt=$((attempt + 1))
      sleep 1
    done
    if ! is_running; then
      printf 'Host llama-server failed to start. See %s\n' "$LOG_FILE" >&2
      tail -n 40 "$LOG_FILE" >&2 || true
      return 1
    fi
  else
    nohup "$@" >"$LOG_FILE" 2>&1 &
    echo "$!" >"$PID_FILE"
  fi
  record_configuration
  if [ "$DEFER_READINESS" = "true" ]; then
    record_identity "$SERVER_COMMAND"
    printf 'Host llama-server started on %s:%s; readiness is delegated to the isolated container path.\n' \
      "$MODEL_HOST" "$MODEL_PORT"
    return
  fi
  wait_ready
  record_identity "$SERVER_COMMAND"
  printf 'Verified model identity receipt: %s\n' "$IDENTITY_FILE"
}

stop_server() {
  if ! is_running; then
    rm -f "$PID_FILE"
    printf 'Host llama-server is not running.\n'
    return
  fi
  pid=$(service_pid)
  kill "$pid"
  attempt=0
  while is_running && [ "$attempt" -lt 30 ]; do
    attempt=$((attempt + 1))
    sleep 1
  done
  if is_running; then
    printf 'Host llama-server did not stop cleanly (PID %s).\n' "$pid" >&2
    return 1
  fi
  if uses_screen; then
    screen -S "$SCREEN_NAME" -X quit >/dev/null 2>&1 || true
  fi
  rm -f "$PID_FILE" "$CONFIG_FILE" "$IDENTITY_FILE"
  printf 'Host llama-server stopped.\n'
}

case "${1:-status}" in
  start) start_server ;;
  stop) stop_server ;;
  restart) stop_server; start_server ;;
  status)
    if is_running; then
      printf 'Host llama-server running with PID %s on %s:%s (host client: http://127.0.0.1:%s/v1)\n' \
        "$(service_pid)" "$MODEL_HOST" "$MODEL_PORT" "$MODEL_PORT"
    else
      printf 'Host llama-server is not running.\n'
      exit 1
    fi
    ;;
  logs) tail -n 100 -f "$LOG_FILE" ;;
  *) printf 'Usage: %s {start|stop|restart|status|logs}\n' "$0" >&2; exit 2 ;;
esac
