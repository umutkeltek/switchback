# Shared setup for the live Codex session-fault scripts. Source it; do not run it.
#
# Builds a throwaway HOME with its own Switchback runtime, Codex homes and fake
# ChatGPT sign-ins, starts a real Switchback tap on spare ports in front of a
# fake Responses API, and points every Codex call (model and chatgpt.com side
# calls) at that fake. Nothing reads or writes the caller's ~/.codex,
# ~/.switchback or live listeners.
#
# Needs: a real `codex` on PATH (or FAULT_LAB_CODEX), python3 with aiohttp, and a
# Switchback server binary (FAULT_LAB_SWITCHBACK_BIN, else target/release or
# target/debug of this checkout).
#
# FAULT_LAB_HEADROOM_PY=<python of a Headroom install> puts a private Headroom
# proxy between the tap and the upstream, as in the live chain. Headroom sends
# ChatGPT sign-ins to wss://chatgpt.com with no override, so in this mode the
# accounts are API-key sign-ins, which Headroom relays through the same
# WebSocket code to OPENAI_TARGET_API_URL.

LAB_LIVE_DIR="${0:A:h}"
LAB_REPO="${LAB_LIVE_DIR:h:h:h}"
LAB_PY="${LAB_LIVE_DIR}/codex_fault_lab.py"
LAB_SB="${FAULT_LAB_SB:-${LAB_REPO}/cli/sb}"
LAB_WRAPPER_SRC="${LAB_REPO}/cli/wrappers/codex-switchback-tap"

lab_fail() {
  print -ru2 -- "FAIL: $*"
  exit 1
}

lab_note() {
  print -r -- "[$(date +%H:%M:%S)] $*"
}

lab_pick_port() {
  python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'
}

lab_wait_port() {
  local port="$1" label="$2" i
  for i in {1..150}; do
    nc -z 127.0.0.1 "$port" 2>/dev/null && return 0
    sleep 0.1
  done
  lab_fail "$label did not listen on 127.0.0.1:$port"
}

lab_sha() {
  [[ -f "$1" ]] || { print -r -- "absent"; return 0; }
  shasum -a 256 "$1" | awk '{print $1}'
}

lab_requirements() {
  LAB_CODEX="${FAULT_LAB_CODEX:-$(command -v codex 2>/dev/null || true)}"
  [[ -x "$LAB_CODEX" ]] || lab_fail "no codex binary (set FAULT_LAB_CODEX)"
  python3 -I -c 'import aiohttp' 2>/dev/null || lab_fail "python3 needs aiohttp"
  command -v nc >/dev/null || lab_fail "nc is required"
  LAB_BIN="${FAULT_LAB_SWITCHBACK_BIN:-}"
  if [[ -z "$LAB_BIN" ]]; then
    local candidate
    for candidate in "${LAB_REPO}/target/release/switchback" "${LAB_REPO}/target/debug/switchback"; do
      [[ -x "$candidate" ]] && { LAB_BIN="$candidate"; break; }
    done
  fi
  [[ -x "$LAB_BIN" ]] || lab_fail "no Switchback server binary (set FAULT_LAB_SWITCHBACK_BIN or cargo build)"
}

lab_cleanup() {
  local pid
  for pid in ${LAB_PIDS[@]:-}; do
    kill "$pid" 2>/dev/null || true
  done
  for pid in ${LAB_PIDS[@]:-}; do
    wait "$pid" 2>/dev/null || true
  done
  if [[ -n "${LAB_KEEP:-}" ]]; then
    print -r -- "kept: $LAB_TMP"
  else
    rm -rf "$LAB_TMP"
  fi
}

# lab_setup <session-mode> [upstream-port]
# Without an upstream port the tap forwards straight to the fake API. Call it at
# the top level of a script and follow it with `trap lab_cleanup EXIT INT TERM`:
# zsh runs an EXIT trap set inside a function when that function returns.
lab_setup() {
  local session_mode="$1" upstream_port="${2:-}"
  lab_requirements
  LAB_TMP="$(mktemp -d "${TMPDIR:-/tmp}/sb-codex-fault-lab.XXXXXX")"
  LAB_PIDS=()

  export HOME="${LAB_TMP}/home"
  export SWITCHBACK_RUNTIME_ROOT="${HOME}/.config/switchback"
  export SB_RUNTIME_ROOT="$SWITCHBACK_RUNTIME_ROOT"
  export SB_CONFIG="${SWITCHBACK_RUNTIME_ROOT}/config/switchback.yaml"
  export SB_ENV="${SWITCHBACK_RUNTIME_ROOT}/config/sb.env"
  export SB_STATE="${SWITCHBACK_RUNTIME_ROOT}/state"
  export SWITCHBACK_STATE_DIR="$SB_STATE"
  export CODEX_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/codex"
  export CLAUDE_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/claude"
  export SB_AUTHREG="${SWITCHBACK_RUNTIME_ROOT}/config/codex-auth"
  export SB_LAUNCH_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/launch-profiles.json"
  export SB_PROFILE_PROJECTION_ROOT="${SB_STATE}/profile-conformance"
  export SB_LANES="${SWITCHBACK_RUNTIME_ROOT}/config/lanes"
  export SB_MAIN_HOME="${HOME}/.codex"
  export SB_NATIVE_CODEX="$LAB_CODEX"
  unset CODEX_HOME SB_SESSION_MODE SWITCHBACK_LEGACY_ENV OPENAI_API_KEY OPENAI_BASE_URL
  mkdir -p "$SB_STATE" "${SWITCHBACK_RUNTIME_ROOT}/config" "$CODEX_PROFILES" "${HOME}/.local/bin" \
    "${HOME}/.codex" "${LAB_TMP}/logs" "${LAB_TMP}/tapstate" "${LAB_TMP}/work"
  print -r -- '{"schema":"switchback/runtime-manifest@1"}' > "${SWITCHBACK_RUNTIME_ROOT}/manifest.json"

  LAB_MOCK_PORT="$(lab_pick_port)"
  LAB_TAP_PORT="$(lab_pick_port)"
  LAB_SERVER_PORT="$(lab_pick_port)"
  export SB_GATEWAY="http://127.0.0.1:${LAB_SERVER_PORT}"
  LAB_MOCK_LOG="${LAB_TMP}/logs/mock.jsonl"
  local tap_upstream="http://127.0.0.1:${upstream_port:-$LAB_MOCK_PORT}"
  LAB_HEADROOM_PORT=""
  if [[ -n "${FAULT_LAB_HEADROOM_PY:-}" ]]; then
    LAB_HEADROOM_PORT="$(lab_pick_port)"
    mkdir -p "${LAB_TMP}/headroom"
    (cd "${LAB_TMP}/headroom" && OPENAI_TARGET_API_URL="$tap_upstream" HEADROOM_TELEMETRY=off \
      exec "$FAULT_LAB_HEADROOM_PY" -m headroom.cli proxy --host 127.0.0.1 --port "$LAB_HEADROOM_PORT" \
      --no-optimize --no-cache --no-telemetry) > "${LAB_TMP}/logs/headroom.out" 2>&1 &
    LAB_PIDS+=($!)
    tap_upstream="http://127.0.0.1:${LAB_HEADROOM_PORT}"
  fi

  {
    print -r -- 'export SB_CODEX_MODEL="gpt-5.5"'
    print -r -- 'export SB_CODEX_EFFORT="low"'
    print -r -- "SB_SESSION_MODE=\"${session_mode}\""
  } > "$SB_ENV"

  local capture_config="${SWITCHBACK_RUNTIME_ROOT}/config/capture.json"
  cat > "$capture_config" <<JSON
{"server":{"bind":"127.0.0.1:${LAB_SERVER_PORT}","privacy_mode":"metadata_only",
 "state_store":{"path":"${LAB_TMP}/tapstate/gateway.sqlite","required":true},
 "trace_log":"${LAB_TMP}/tapstate/traces.jsonl","usage_log":"${LAB_TMP}/tapstate/usage.jsonl",
 "taps":[{"id":"codex-fault-lab","bind":"127.0.0.1:${LAB_TAP_PORT}","upstream":"${tap_upstream}",
          "capture_bodies":true,"headers":{"x-switchback-harness":"codex"}}]},
 "providers":[],"routes":[]}
JSON
  chmod 600 "$capture_config"
  local route="${SWITCHBACK_RUNTIME_ROOT}/config/native-codex-capture.json"
  print -r -- "{\"schema\":\"switchback/native-codex-capture@1\",\"tap_port\":${LAB_TAP_PORT},\"service_label\":\"ai.switchback.fault-lab-absent\",\"capture_config\":\"${capture_config}\",\"capture_config_sha256\":\"$(lab_sha "$capture_config")\"}" > "$route"
  chmod 600 "$route"

  cp "$LAB_WRAPPER_SRC" "${HOME}/.local/bin/codex-switchback-tap"
  chmod 755 "${HOME}/.local/bin/codex-switchback-tap"
  mkdir -p "${LAB_TMP}/pathbin"
  ln -s "$LAB_CODEX" "${LAB_TMP}/pathbin/codex"
  export PATH="${LAB_TMP}/pathbin:${HOME}/.local/bin:${PATH}"

  python3 -I "$LAB_PY" mock "$LAB_MOCK_PORT" "$LAB_MOCK_LOG" > "${LAB_TMP}/logs/mock.out" 2>&1 &
  LAB_PIDS+=($!)
  lab_wait_port "$LAB_MOCK_PORT" "fake Responses API"
  (cd "${LAB_TMP}/tapstate" && exec "$LAB_BIN" serve --config "$capture_config") > "${LAB_TMP}/logs/tap.out" 2>&1 &
  LAB_PIDS+=($!)
  lab_wait_port "$LAB_TAP_PORT" "Switchback tap"
  [[ -z "$LAB_HEADROOM_PORT" ]] || lab_wait_port "$LAB_HEADROOM_PORT" "Headroom"
}

# lab_account <name> <account-id> : default lives in ~/.codex, others in their own home.
lab_account() {
  local name="$1" account_id="$2" home
  if [[ "$name" == default ]]; then
    home="${HOME}/.codex"
  else
    home="${CODEX_PROFILES}/${name}"
  fi
  mkdir -p "$home"
  [[ -z "${FAULT_LAB_HEADROOM_PY:-}" ]] || account_id=api-key
  python3 -I "$LAB_PY" auth "$(lab_account_label "$name")" "$account_id" > "${home}/auth.json"
  chmod 600 "${home}/auth.json"
  print -r -- "chatgpt_base_url = \"http://127.0.0.1:${LAB_MOCK_PORT}/backend-api/\"" > "${home}/config.toml"
}

lab_account_label() {
  [[ "$1" == default ]] && print -r -- alpha || print -r -- "$1"
}

lab_codex_home() {
  [[ "$1" == default ]] && print -r -- "${HOME}/.codex" || print -r -- "${CODEX_PROFILES}/$1"
}

lab_prompt() {
  print -r -- "LONGTASK tag=$1 steps=$2 delay=$3 stream=${4:-0}"
}

# lab_report <tag> -> JSON summary of the fake API log for that session
lab_report() {
  python3 -I "$LAB_PY" report "$LAB_MOCK_LOG" "$1"
}

lab_json() {
  python3 -I -c 'import json,sys; d=json.loads(sys.argv[1]); v=d
for k in sys.argv[2].split("."): v=v[k] if not k.isdigit() else v[int(k)]
print(json.dumps(v) if isinstance(v,(list,dict)) else v)' "$1" "$2"
}

lab_wait_step() {
  local tag="$1" step="$2" limit="${3:-60}" i
  for i in $(seq 1 $((limit * 10))); do
    if [[ "$(lab_json "$(lab_report "$tag")" steps_answered)" -ge "$step" ]]; then
      return 0
    fi
    sleep 0.1
  done
  lab_fail "session $tag never reached step $step"
}
