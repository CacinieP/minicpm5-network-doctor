#!/usr/bin/env bash
# Start/stop helper for the MiniCPM5-2B llama-server that MiniCPM Network Doctor talks to.
#
# The CLI is only an OpenAI-compatible client: it never starts, stops, or supervises the model
# server (see "How to use it" in README.md). This script is the piece the README refers to as the
# macOS ".command" wrapper, so start/stop/log handling stays out of the diagnosis loop.
#
# It starts nothing automatically, installs no launchd job, and never runs sudo. Nothing here
# changes system state beyond the model-server process it owns through its pid file.
#
# Usage:
#   minicpm-server.command                  # menu (or usage when stdin is not a terminal)
#   minicpm-server.command start|stop|restart|status|log [lines]
#   minicpm-server.command --help
#
# Environment (all optional):
#   MINICPM_MODEL_FILE    GGUF path. Default: first of ~/models/MiniCPM5-2B-Q4_K_M.gguf,
#                         ~/models/MiniCPM5-2B-Q8_0.gguf, ~/models/MiniCPM5-2B-*.gguf
#   MINICPM_LLAMA_SERVER  llama-server binary. Default: llama-server from PATH
#   MINICPM_PORT          Default 8080 (the CLI's default endpoint is 127.0.0.1:8080/v1)
#   MINICPM_HOST          Default 127.0.0.1
#   MINICPM_ALIAS         Default minicpm5-2b (matches the CLI's default --model)
#   MINICPM_CTX           Default 65536
#   MINICPM_GPU_LAYERS    Default 99
#   MINICPM_SERVER_ARGS   Extra llama-server arguments, appended last
#   MINICPM_LOG           Log file (default: ~/Library/Logs/minicpm-server.log on macOS,
#                         $XDG_STATE_HOME/minicpm-server/server.log elsewhere)
#   MINICPM_PID_FILE      Default: alongside the log
#   MINICPM_START_TIMEOUT Seconds to wait for /health after start. Default 180
#   MINICPM_STOP_TIMEOUT  Seconds to wait after SIGTERM before SIGKILL. Default 30
#
# Exit codes: 0 ok, 1 not running / failed, 2 usage error.

set -euo pipefail

PROG="$(basename "$0")"
PORT="${MINICPM_PORT:-8080}"
HOST="${MINICPM_HOST:-127.0.0.1}"
ALIAS="${MINICPM_ALIAS:-minicpm5-2b}"
CTX="${MINICPM_CTX:-65536}"
GPU_LAYERS="${MINICPM_GPU_LAYERS:-99}"
START_TIMEOUT="${MINICPM_START_TIMEOUT:-180}"
STOP_TIMEOUT="${MINICPM_STOP_TIMEOUT:-30}"
LLAMA_BIN="${MINICPM_LLAMA_SERVER:-llama-server}"
BASE_URL="http://${HOST}:${PORT}"

default_log_file() {
  if [ "$(uname -s)" = "Darwin" ]; then
    printf '%s\n' "$HOME/Library/Logs/minicpm-server.log"
  else
    printf '%s\n' "${XDG_STATE_HOME:-$HOME/.local/state}/minicpm-server/server.log"
  fi
}

LOG_FILE="${MINICPM_LOG:-$(default_log_file)}"
PID_FILE="${MINICPM_PID_FILE:-$(dirname "$LOG_FILE")/minicpm-server.pid}"

say() { printf '%s\n' "$*"; }
err() { printf 'error: %s\n' "$*" >&2; }

usage() {
  cat <<USAGE
$PROG - start/stop the MiniCPM5-2B llama-server for MiniCPM Network Doctor

  $PROG start            start the server and wait until /health answers
  $PROG stop             stop the server recorded in the pid file
  $PROG restart          stop, then start
  $PROG status           report pid, health, and served models
  $PROG log [lines]      tail the server log (default 40 lines)
  $PROG menu             interactive menu (default when run with no arguments)
  $PROG --help           this text

Endpoint: $BASE_URL/v1  (model alias: $ALIAS)
Model file, binary, port, context and log path come from the environment; see the header of
this script or README.md. The server is started in the background and is never installed as a
login item, so it stays down after a reboot until you run "start" again.
USAGE
}

# --- helpers -----------------------------------------------------------------------------------

find_model_file() {
  if [ -n "${MINICPM_MODEL_FILE:-}" ]; then
    [ -f "$MINICPM_MODEL_FILE" ] || return 1
    printf '%s\n' "$MINICPM_MODEL_FILE"
    return 0
  fi
  local candidate
  for candidate in "$HOME/models/MiniCPM5-2B-Q4_K_M.gguf" "$HOME/models/MiniCPM5-2B-Q8_0.gguf"; do
    if [ -f "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  for candidate in "$HOME"/models/MiniCPM5-2B-*.gguf; do
    if [ -f "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

llama_bin_path() {
  if [ -x "$LLAMA_BIN" ]; then
    printf '%s\n' "$LLAMA_BIN"
    return 0
  fi
  command -v "$LLAMA_BIN" 2>/dev/null && return 0
  return 1
}

# PID from the pid file, but only while that PID still belongs to the llama-server binary we
# started: a recycled PID must never be signalled.
running_pid() {
  [ -f "$PID_FILE" ] || return 1
  local pid
  pid="$(tr -dc '0-9' <"$PID_FILE" 2>/dev/null || true)"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  local command
  command="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  case "$command" in
    *llama-server*|*"$(basename "$LLAMA_BIN")"*) printf '%s\n' "$pid" ;;
    *) return 1 ;;
  esac
}

health_code() {
  # curl already writes 000 when the connection fails; the trailing "|| true" only keeps
  # `set -e` quiet, it must not append a second code.
  curl -s -o /dev/null -m 3 -w '%{http_code}' "$BASE_URL/health" 2>/dev/null || true
}

health_state() {
  case "$(health_code)" in
    200) printf 'ready' ;;
    503) printf 'loading' ;;
    *) printf 'down' ;;
  esac
}

port_answers() { [ "$(health_code)" != "000" ]; }

served_models() {
  curl -s -m 5 "$BASE_URL/v1/models" 2>/dev/null |
    tr '{' '\n' |
    sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' |
    paste -sd ' ' - 2>/dev/null || true
}

tail_log() {
  local lines="${1:-40}"
  if [ -f "$LOG_FILE" ]; then
    say "--- $LOG_FILE (last $lines lines) ---"
    tail -n "$lines" "$LOG_FILE"
  else
    say "no log yet at $LOG_FILE"
  fi
}

# --- commands ----------------------------------------------------------------------------------

cmd_start() {
  if pid="$(running_pid)"; then
    say "already running (pid $pid, $(health_state)) at $BASE_URL"
    return 0
  fi
  if port_answers; then
    err "something already answers on $BASE_URL/health, so a second model would be loaded twice."
    err "If that is an unrelated service, use MINICPM_PORT=<free port> and point the CLI at it;"
    err "if it is a llama-server you started by hand, stop it first or adopt it with"
    err "  echo <pid> > $PID_FILE"
    return 1
  fi

  local bin model
  if ! bin="$(llama_bin_path)"; then
    err "llama-server not found: '$LLAMA_BIN' is not executable and not on PATH."
    err "Build or install llama.cpp, then set MINICPM_LLAMA_SERVER=/path/to/llama-server."
    return 1
  fi
  if ! model="$(find_model_file)"; then
    if [ -n "${MINICPM_MODEL_FILE:-}" ]; then
      err "model file not found: $MINICPM_MODEL_FILE"
    else
      err "no MiniCPM5-2B GGUF found under ~/models."
      err "Download one (Q4_K_M is the reference configuration) and set MINICPM_MODEL_FILE=/path."
    fi
    return 1
  fi

  mkdir -p "$(dirname "$LOG_FILE")" "$(dirname "$PID_FILE")"
  # shellcheck disable=SC2086 # MINICPM_SERVER_ARGS is intentionally word-split.
  nohup "$bin" \
    -m "$model" \
    --alias "$ALIAS" \
    --host "$HOST" \
    --port "$PORT" \
    -ngl "$GPU_LAYERS" \
    -c "$CTX" \
    -ctk q8_0 -ctv q8_0 \
    --parallel 1 \
    ${MINICPM_SERVER_ARGS:-} >>"$LOG_FILE" 2>&1 &
  local pid=$!
  printf '%s\n' "$pid" >"$PID_FILE"
  say "starting $bin (pid $pid) with $(basename "$model") on $BASE_URL"
  say "log: $LOG_FILE"

  local waited=0 state
  while [ "$waited" -lt "$START_TIMEOUT" ]; do
    state="$(health_state)"
    if [ "$state" = "ready" ]; then
      say "ready after ${waited}s: $BASE_URL/v1  (models: $(served_models))"
      say "next: minicpm-network-doctor --check-server"
      return 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$PID_FILE"
      err "llama-server exited during startup. Last log lines:"
      tail_log 20 >&2
      return 1
    fi
    sleep 2
    waited=$((waited + 2))
  done
  err "still $state after ${START_TIMEOUT}s (pid $pid is alive, raise MINICPM_START_TIMEOUT"
  err "for a large context or a cold cache). Last log lines:"
  tail_log 20 >&2
  return 1
}

cmd_stop() {
  local pid
  if ! pid="$(running_pid)"; then
    rm -f "$PID_FILE"
    if port_answers; then
      err "no pid file, but something still answers on $BASE_URL/health; not killing it."
      err "Stop that process yourself, or remove the port from the way with MINICPM_PORT."
      return 1
    fi
    say "not running"
    return 0
  fi

  kill -TERM "$pid" 2>/dev/null || true
  local waited=0
  while [ "$waited" -lt "$STOP_TIMEOUT" ]; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
    waited=$((waited + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    say "did not exit after ${waited}s, sending SIGKILL to $pid"
    kill -KILL "$pid" 2>/dev/null || true
    sleep 1
  fi
  rm -f "$PID_FILE"
  if port_answers; then
    err "$BASE_URL/health still answers after stopping $pid"
    return 1
  fi
  say "stopped (pid $pid)"
}

cmd_status() {
  local pid state models
  state="$(health_state)"
  models="$(served_models)"
  if pid="$(running_pid)"; then
    say "pid:     $pid"
  else
    say "pid:     none recorded in $PID_FILE"
  fi
  say "health:  $state ($BASE_URL/health)"
  [ -n "$models" ] && say "models:  $models"
  say "alias:   $ALIAS   endpoint: $BASE_URL/v1"
  say "log:     $LOG_FILE"
  [ "$state" = "down" ] && return 1
  return 0
}

cmd_log() { tail_log "${1:-40}"; }

cmd_restart() {
  cmd_stop || true
  cmd_start
}

cmd_menu() {
  command -v curl >/dev/null || {
    err "curl is required"
    return 2
  }
  while true; do
    say ""
    say "MiniCPM5-2B server  ($(health_state) at $BASE_URL)"
    say "  1) start    2) stop    3) restart    4) status    5) log    6) quit"
    printf 'choose: '
    local choice
    read -r choice || choice=6
    case "$choice" in
      1) cmd_start || true ;;
      2) cmd_stop || true ;;
      3) cmd_restart || true ;;
      4) cmd_status || true ;;
      5) cmd_log 40 ;;
      6 | q | "") return 0 ;;
      *) say "unknown choice: $choice" ;;
    esac
  done
}

main() {
  command -v curl >/dev/null || {
    err "curl is required"
    return 2
  }
  case "${1:-}" in
    "") if [ -t 0 ]; then cmd_menu; else usage; fi ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    restart) cmd_restart ;;
    status) cmd_status ;;
    log) cmd_log "${2:-40}" ;;
    menu) cmd_menu ;;
    -h | --help | help) usage ;;
    *) err "unknown command: $1"; usage >&2; return 2 ;;
  esac
}

main "$@"
