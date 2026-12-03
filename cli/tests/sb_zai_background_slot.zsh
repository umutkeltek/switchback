#!/bin/zsh
# The z.ai background slot: every background run on the z.ai key (claude -p, codex exec,
# direct or Headroom lane) shares ONE lock; interactive runs never wait.
set -uo pipefail

ROOT="${0:A:h:h}"
SB="${SB_UNDER_TEST:-${ROOT}/sb}"
TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEST_ROOT"' EXIT

export HOME="${TEST_ROOT}/home"
export SWITCHBACK_RUNTIME_ROOT="${HOME}/.config/switchback"
export SB_CONFIG="${SWITCHBACK_RUNTIME_ROOT}/config/switchback.yaml"
export SB_ENV="${SWITCHBACK_RUNTIME_ROOT}/config/sb.env"
export SB_STATE="${SWITCHBACK_RUNTIME_ROOT}/state"
export SB_LANES="${SWITCHBACK_RUNTIME_ROOT}/config/lanes"
export CODEX_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/codex"
export CLAUDE_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/claude"
export SB_AUTHREG="${SWITCHBACK_RUNTIME_ROOT}/config/codex-auth"
export SB_LAUNCH_PROFILES="${SWITCHBACK_RUNTIME_ROOT}/config/launch-profiles.json"
export SB_SOURCE_ONLY=1
unset SB_ZAI_BG_GATE SB_ZAI_BG_WAIT SB_ZAI_BG_LOCK
mkdir -p "$SB_STATE" "$SB_LANES"
print -r -- '{}' > "${SWITCHBACK_RUNTIME_ROOT}/manifest.json"
print -r -- 'SB_LANE_NAME="zai"' > "${SB_LANES}/zai.env"
print -r -- 'SB_LANE_NAME="other"' > "${SB_LANES}/other.env"
source "$SB"

failures=0
fail() { print -ru2 -- "FAIL: $*"; (( failures++ )); }
ok() { print -r -- "ok - $*"; }
LOCK="${SB_STATE}/zai-background.lock"

# 1. Which runs are background runs.
expect_bg() { _zai_background_run "$@" && ok "background: $*" || fail "should be background: $*"; }
expect_fg() { _zai_background_run "$@" && fail "should be interactive: $*" || ok "interactive: $*"; }
expect_bg claude -p "say hi"
expect_bg claude --model glm-5.4 --print "say hi"
expect_fg claude --output-format stream-json --verbose --input-format stream-json
expect_fg claude "explain the -p flag"
expect_fg claude
expect_bg codex exec "say hi"
expect_bg codex -a never e -
expect_bg codex -c 'web_search="disabled"' -m glm-5.4 --skip-git-repo-check exec -
expect_bg codex review
expect_fg codex app-server
expect_fg codex -c 'model_providers.sblane-zai.base_url="http://127.0.0.1:1/x"' -c 'web_search="disabled"' app-server
expect_fg codex -c exec app-server
expect_fg codex "fix the exec path"
expect_fg codex
expect_bg codex --remote ws://127.0.0.1:1 exec x
# An option missing its value must not hang the parser (zsh `shift 2` with one arg left does not shift).
for lone in -m -c --enable; do
  out="$( (timeout 5 zsh -c "source '$SB'; _zai_background_run codex $lone; print rc=\$?") 2>&1 )"
  [[ "$out" == *"rc=1"* ]] && ok "codex $lone without a value ends the parse" || fail "codex $lone hung or failed: $out"
done

# 2. Every z.ai lane runner takes the slot; another lane does not.
for runner in _run_claude_lane _run_claude_lane_direct _run_codex_lane _run_codex_lane_direct; do
  out="$( _zai_background_slot() { print -r -- "slot:$*"; exit 42; }; "$runner" zai -p probe 2>&1 )"; rc=$?
  [[ $rc == 42 && "$out" == *"slot:"*"-p probe"* ]] && ok "$runner zai asks for the slot" \
    || fail "$runner zai did not ask for the slot (rc=$rc): $out"
  out="$( _zai_background_slot() { print -r -- "slot:$*"; exit 42; }; "$runner" other -p probe 2>&1 )"
  [[ "$out" != *"slot:"* ]] && ok "$runner other lane skips the slot" || fail "$runner other lane asked for the slot"
done
: >> "$LOCK"

holder_start() {   # hold the slot the way a launcher does: take it, then exec the client
  ( _zai_background_slot claude -p hold && exec sleep "$1" ) &
  HOLDER=$!
  local i; for i in {1..50}; do
    zsh -c "zmodload zsh/system; zsystem flock -t 0 '$LOCK'" 2>/dev/null || return 0
    sleep 0.1
  done
  fail "holder never took the slot"
}

# 3. The slot survives the exec into the client.
holder_start 3
zsh -c "zmodload zsh/system; zsystem flock -t 0 '$LOCK'" 2>/dev/null \
  && fail "slot was released at exec" || ok "slot is held across exec while the client runs"

# 4. A second background run waits; past its wait it exits 75 with a plain message.
out="$( SB_ZAI_BG_WAIT=1 zsh -c "source '$SB'; _zai_background_slot codex exec x; print ran" 2>&1 )"; rc=$?
[[ $rc == 75 && "$out" == *"giving up (exit 75)"* && "$out" != *ran* ]] \
  && ok "second background run exits 75 after its wait" || fail "second run: rc=$rc out=$out"

# 5. Interactive runs and the off switch never wait.
t0=$SECONDS
out="$( zsh -c "source '$SB'; _zai_background_slot claude --input-format stream-json; print ran" 2>&1 )"
[[ "$out" == ran && $(( SECONDS - t0 )) -le 1 ]] && ok "interactive run does not wait" || fail "interactive: $out"
out="$( SB_ZAI_BG_GATE=0 zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"
[[ "$out" == ran ]] && ok "SB_ZAI_BG_GATE=0 skips the slot" || fail "gate off: $out"

# 6. A queued run gets the slot when the holder exits, and says so.
out="$( SB_ZAI_BG_WAIT=30 zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"; rc=$?
[[ $rc == 0 && "$out" == *"waiting in line"* && "$out" == *"got the z.ai background slot after"* && "$out" == *ran ]] \
  && ok "queued run waits in line, then runs" || fail "queued: rc=$rc out=$out"
wait "$HOLDER" 2>/dev/null

# 7. An unusable lock path runs without the slot instead of failing the job.
out="$( SB_ZAI_BG_LOCK="${TEST_ROOT}/missing/dir/lock" zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"
[[ "$out" == *"without the shared slot"* && "$out" == *ran ]] && ok "unusable lock path runs without the slot" \
  || fail "bad lock path: $out"

(( failures == 0 )) || { print -ru2 -- "${failures} failure(s)"; exit 1; }
print "ok - z.ai background slot"
