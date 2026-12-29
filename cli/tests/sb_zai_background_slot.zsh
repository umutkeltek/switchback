#!/bin/zsh
# The z.ai start rule covers both quotas and shared slots. Background runs queue.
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
unset SB_ZAI_BG_GATE SB_ZAI_BG_WAIT SB_ZAI_BG_LOCK SB_ZAI_MAX_USED_PCT SB_INVOKE_MODEL
export SB_ZAI_SLOTS=1   # cases 1 to 10; case 11 tests the default of two
export SB_ZAI_LIMITS_CMD="${TEST_ROOT}/meter" FAKE_USED=10 FAKE_WEEK=10
unset FAKE_WEEK_STATE
mkdir -p "$SB_STATE" "$SB_LANES"
print -r -- '{}' > "${SWITCHBACK_RUNTIME_ROOT}/manifest.json"
print -r -- 'SB_LANE_NAME="zai"' > "${SB_LANES}/zai.env"
print -r -- 'SB_LANE_NAME="other"' > "${SB_LANES}/other.env"
cat > "$SB_ZAI_LIMITS_CMD" <<'METER'
#!/bin/zsh
[[ "$FAKE_USED" == broken ]] && exit 1
[[ "$FAKE_USED" == unreadable ]] && { print '{"accounts":[{"windows":[]}]}'; exit 0; }
print -r -- '{"accounts":[{"windows":[{"name":"tokens_300m","state":"fresh","used_percent":'$FAKE_USED',"resets_at":"2026-12-23T05:23:22.000Z"},{"name":"tokens_10080m","state":"'${FAKE_WEEK_STATE:-fresh}'","used_percent":'$FAKE_WEEK',"resets_at":"2026-12-30T20:19:59.983Z"}]}]}'
METER
chmod +x "$SB_ZAI_LIMITS_CMD"
zmodload zsh/datetime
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
[[ $rc == 75 && "$out" == *"no slot opened"* && "$out" != *ran* ]] \
  && ok "second background run exits 75 after its wait" || fail "second run: rc=$rc out=$out"

# 5. Any other start is refused at once while a worker runs; the off switch lets it through.
start() { zsh -c "source '$SB'; _zai_background_slot \"\$@\"; print ran" start "$@" 2>&1 </dev/null; }
T3_START=(claude --output-format stream-json --verbose --input-format stream-json --model 'glm-5.4[1m]')
holder_start 20
t0=$SECONDS
out="$(start "${T3_START[@]}")"; rc=$?
[[ $rc == 75 && "$out" == *"slots are taken (running: process "<->")"*"use another account." && "$out" != *ran && $(( SECONDS - t0 )) -le 8 ]] \
  && ok "second worker is refused at once" || fail "second worker: rc=$rc out=$out"
out="$(start "${T3_START[@]}" --resume abc)"; rc=$?
[[ $rc == 75 && "$out" == *"slots are taken"* ]] && ok "a resumed chat is refused too while another runs" || fail "resume while held: rc=$rc out=$out"
for free in "claude --version" "claude --workflows --mcp-all --skills --version" "claude --mcp-servers a,b mcp list" "claude --no-session-persistence --input-format stream-json" "codex app-server"; do
  [[ "$(start ${=free})" == ran ]] && ok "starts no worker, never refused: $free" || fail "should pass: $free"
done
out="$( SB_ZAI_BG_GATE=0 zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"
[[ "$out" == ran ]] && ok "SB_ZAI_BG_GATE=0 skips the slot" || fail "gate off: $out"

# A killed worker frees the slot.
kill -9 "$HOLDER"; wait "$HOLDER" 2>/dev/null
out="$(start "${T3_START[@]}")"; rc=$?
[[ $rc == 0 && "$out" == ran ]] && ok "a killed worker frees the slot" || fail "after kill: rc=$rc out=$out"

# 6. A queued run gets the slot when the holder exits, and says so.
holder_start 3
out="$( SB_ZAI_BG_WAIT=30 zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"; rc=$?
[[ $rc == 0 && "$out" == *"waiting in line"* && "$out" == *"got a z.ai background slot after"* && "$out" == *ran ]] \
  && ok "queued run waits in line, then runs" || fail "queued: rc=$rc out=$out"
wait "$HOLDER" 2>/dev/null

# 7. An unusable lock path runs without the slot instead of failing the job.
out="$( SB_ZAI_BG_LOCK="${TEST_ROOT}/missing/dir/lock" zsh -c "source '$SB'; _zai_background_slot claude -p x; print ran" 2>&1 )"
[[ "$out" == *"without the shared slot"* && "$out" == *ran ]] && ok "unusable lock path runs without the slot" \
  || fail "bad lock path: $out"

# 8. The 5-hour window: 50% refuses a new start, only 100% refuses a resumed chat, unreadable passes.
export FAKE_USED=49
[[ "$(start claude)" == ran ]] && ok "49% used starts" || fail "49% should start"
export FAKE_USED=50
for args in "claude" "claude -p x" "codex exec x"; do
  out="$(start ${=args})"; rc=$?
  [[ $rc == 75 && "$out" == *"50% used"*"2026-12-23 05:24Z"* && "$out" != *ran ]] \
    && ok "50% used refuses: $args" || fail "50%: $args rc=$rc out=$out"
done
[[ "$(start claude --resume abc)" == ran ]] && ok "50% used lets a resumed chat go on" || fail "resume at 50%"
export FAKE_USED=100
out="$(start claude --resume abc)"; rc=$?
[[ $rc == 75 && "$out" == *"100% used"* ]] && ok "100% used refuses a resumed chat" || fail "resume at 100%: rc=$rc out=$out"
# T3 shows only the stream-json protocol, so the reason must be the result of its first message.
frames=$'{"type":"control_request","request_id":"r1","request":{"subtype":"initialize"}}\n{"type":"control_request","request_id":"r2","request":{"subtype":"mcp_set_servers","servers":{}}}\n{"type":"user","uuid":"u1","message":{"role":"user","content":"hi"}}'
out="$(print -r -- "$frames" | zsh -c "source '$SB'; _zai_background_slot claude --input-format stream-json --session-id s1; print ran" 2>/dev/null)"; rc=$?
[[ $rc == 75 ]] && print -r -- "$out" | jq -se 'length == 3 and .[0].response.request_id == "r1" and .[1].response.response.errors == {}
    and .[2].is_error and .[2].session_id == "s1" and (.[2].result | test("^API Error: z.ai start refused: .*100% used.*05:24Z"))' >/dev/null \
  && ok "a stream-json caller reads the reason as its result" || fail "stream refusal: rc=$rc out=$out"
export FAKE_USED=unreadable
out="$(start claude)"; rc=$?
[[ $rc == 0 && "$out" == *"could not be read"*ran ]] && ok "unreadable usage lets one worker through and says so" || fail "unreadable: rc=$rc out=$out"
export FAKE_USED=10

out="$(FAKE_USED=broken start claude)"; rc=$?
[[ $rc == 0 && "$out" == *"could not be read"*ran ]] && ok "failed meter warns and starts" || fail "meter failed: $out"
out="$(FAKE_USED=1 FAKE_WEEK=93 start "${T3_START[@]}")"; rc=$?
[[ $rc == 75 && "$out" == *"week is 93% used"*"under 90%"*"2026-12-30 20:20Z"* && "$out" != *ran ]] \
  && ok "a quiet window cannot hide the nearly full week" || fail "week: rc=$rc out=$out"
out="$(FAKE_WEEK=90 start codex exec x)"; rc=$?
[[ $rc == 75 && "$out" == *"week is 90% used"* ]] && ok "weekly boundary includes background runs" || fail "90%: $out"
[[ "$(FAKE_USED=49 FAKE_WEEK=89.9 start claude)" == ran ]] && ok "a normal start below both limits" || fail "normal start"
[[ "$(FAKE_WEEK=99 start claude --resume abc)" == ran ]] && ok "a resume can finish below the weekly cap" || fail "weekly resume"
out="$(FAKE_WEEK=100 start claude --resume abc)"; rc=$?
[[ $rc == 75 && "$out" == *"week is 100% used"* ]] && ok "a full week stops a resume" || fail "weekly cap: $out"
out="$(FAKE_USED=null FAKE_WEEK=93 start claude)"; rc=$?
[[ $rc == 75 && "$out" == *"week is 93% used"* ]] && ok "missing five-hour use cannot mask the week" || fail "partial week: $out"
out="$(FAKE_USED=55 FAKE_WEEK='"bad"' start claude)"; rc=$?
[[ $rc == 75 && "$out" == *"55% used"* ]] && ok "bad week cannot mask the window" || fail "partial window: $out"
out="$(FAKE_WEEK_STATE=stale FAKE_WEEK=100 start claude)"; rc=$?
[[ $rc == 0 && "$out" == *"could not be read"*ran ]] && ok "stale week stays unknown" || fail "stale week: $out"

# 9. `sb zai-slot hold`: holds while its input is open, for a server that carries many chats.
hold() { zsh -c "source '$SB'; sb_zai_slot hold" 2>&1; }
out="$(FAKE_WEEK=100 FAKE_USED=0 hold </dev/null)"; rc=$?
[[ $rc == 75 && "$out" == *"week is 100% used"* && "$out" != *"ok"* ]] && ok "slot hold returns the weekly refusal" || fail "weekly hold: $out"
( sleep 6 | hold > "${TEST_ROOT}/hold.out" ) & sleep 2
[[ "$(<"${TEST_ROOT}/hold.out")" == ok ]] && ok "zai-slot hold answers ok" || fail "hold: $(<"${TEST_ROOT}/hold.out")"
FAKE_USED=10 SB_ZAI_BG_WAIT=0 zsh -c "source '$SB'; _zai_background_slot claude -p x" >/dev/null 2>&1; rc=$?
[[ $rc == 75 ]] && ok "zai-slot hold keeps others out" || fail "hold did not hold: rc=$rc"
wait
[[ "$(start claude)" == ran ]] && ok "zai-slot hold ends with its input" || fail "hold outlived its input"

# 10. The short model, unless the caller names one.
NATIVE_CLAUDE="${TEST_ROOT}/claude"
print -r -- $'#!/bin/sh\nprintf "%s\\n" "$@"' > "$NATIVE_CLAUDE"; chmod +x "$NATIVE_CLAUDE"
launch() { local l="$1"; shift; ( _exec_claude_provider_mode "$l" http://127.0.0.1:1 token m m m m high "" n d "$@" ) 2>/dev/null; }
for l in zai-lane other-lane; do
  h="$(_claude_provider_home "$l")"; mkdir -p "$h"; print -r -- '{"model":"glm-5.4[1m]"}' > "$h/settings.json"
done
[[ "$(launch zai-lane -p x)" == *$'--model\nglm-5.4\n'* ]] && ok "z.ai starts the short model by default" || fail "short model: $(launch zai-lane -p x)"
out="$(launch zai-lane --model 'glm-5.4[1m]' -p x)"
[[ "$out" == *'glm-5.4[1m]'* && "$out" != *$'--model\nglm-5.4\n'* ]] && ok "the long model stays when named" || fail "long model: $out"
[[ "$(launch other-lane -p x)" != *--model* ]] && ok "another lane keeps its model" || fail "other lane got a model"

# 11. Two slots by default. The first lock file is the one an older sb waits on.
unset SB_ZAI_SLOTS
worker() { zsh -c "source '$SB'; _zai_background_slot claude -p x && exec sleep \$1" w "$1" >/dev/null 2>&1 & }
taken() { local n=0 f; for f in "$LOCK" "$LOCK".*(N); do [[ -n "$(_zai_slot_holder "$f")" ]] && (( n++ )); done; print $n; }
until_taken() { local i; for i in {1..100}; do [[ "$(taken)" == "$1" ]] && return 0; sleep 0.1; done; return 1; }
worker 60; W1=$!; until_taken 1
for pct in 20 49 50; do
  out="$(FAKE_USED=$pct start "${T3_START[@]}")"; rc=$?
  [[ $rc == 75 && "$out" == *"another worker"*"5-hour window is ${pct}% used"*"under 20%"* && "$out" != *ran ]] \
    && ok "second worker refused at $pct%" || fail "concurrent $pct%: rc=$rc out=$out"
done
out="$(SB_ZAI_MAX_USED_PCT=15 FAKE_USED=16 start claude)"; rc=$?
[[ $rc == 75 && "$out" == *"under 15%"* ]] && ok "a stricter local limit still wins" || fail "override: $out"
[[ "$(FAKE_USED=19.9 start claude)" == ran ]] && ok "a second worker starts below 20%" || fail "second worker at 19.9%"
[[ "$(FAKE_USED=49 start claude --resume abc)" == ran ]] && ok "a second worker can resume" || fail "second resume"
worker 60; W2=$!
until_taken 2 && ok "two workers run at once" || fail "two workers: $(taken) slots taken"
out="$(start "${T3_START[@]}")"; rc=$?
[[ $rc == 75 && "$out" == *"all 2 z.ai slots are taken (running: process "<->", "<->")"*"use another account." && "$out" != *ran ]] \
  && ok "a third worker is refused and names both" || fail "third worker: rc=$rc out=$out"
out="$( SB_ZAI_BG_WAIT=1 start claude -p x )"; rc=$?
[[ $rc == 75 && "$out" == *"no slot opened"* ]] && ok "a third background run waits" || fail "third background: rc=$rc out=$out"
out="$( SB_ZAI_BG_WAIT=0 start codex exec x )"; rc=$?
[[ $rc == 75 ]] && ok "codex shares the same two slots" || fail "third codex: rc=$rc out=$out"
[[ "$( SB_ZAI_SLOTS=3 start claude )" == ran ]] && ok "SB_ZAI_SLOTS=3 opens a third" || fail "three slots"
out="$( SB_ZAI_SLOTS=none SB_ZAI_BG_WAIT=0 start claude -p x )"; rc=$?
[[ $rc == 75 && "$out" == *"using 2"* ]] && ok "a bad SB_ZAI_SLOTS means 2" || fail "bad setting: rc=$rc out=$out"
for dead in $W1 $W2; do
  kill -9 $dead; wait $dead 2>/dev/null
  [[ "$(taken)" == 1 && "$(start claude)" == ran ]] && ok "a killed worker frees its own slot" || fail "after kill: $(taken) taken"
  [[ $dead == $W1 ]] && { worker 60; W3=$!; until_taken 2; }
done
kill -9 $W3; wait $W3 2>/dev/null

# An older sb waits only for the first file. It and new starts together stay at two.
zsh -c "zmodload zsh/system; zsystem flock -e '$LOCK'; exec sleep 60" & OLD=$!; until_taken 1
out="$(FAKE_USED=25 start claude)"; rc=$?
[[ $rc == 75 && "$out" == *"under 20%"* ]] && ok "the original lock counts even when the other file is free" || fail "old holder: $out"
worker 60; W1=$!; until_taken 2
[[ "$( SB_ZAI_BG_WAIT=0 start claude -p x )" == *"no slot opened"* ]] && ok "an older worker counts as one of the two" || fail "old and new together passed two"
zsh -c "zmodload zsh/system; zsystem flock -e -t 40 -i 0.2 '$LOCK' && exec sleep 60" & WAITER=$!
kill -9 $OLD; wait $OLD 2>/dev/null; until_taken 2
[[ "$( SB_ZAI_BG_WAIT=0 start claude -p x )" == *"no slot opened"* ]] && ok "an older waiter that moves up counts too" || fail "older waiter was not counted"
kill -9 $W1 $WAITER; wait $W1 $WAITER 2>/dev/null

# Many starts at the same instant: exactly two get in, every round.
for round in 1 2 3; do
  go=$(( EPOCHSECONDS + 3 )); rm -f "${TEST_ROOT}"/won.*(N)
  for i in {1..12}; do
    zsh -c "source '$SB'; zmodload zsh/datetime; while (( EPOCHREALTIME < $go )); do :; done
      SB_ZAI_BG_WAIT=0 _zai_background_slot claude -p x && { : > '${TEST_ROOT}/won.$i'; exec sleep 25 }" >/dev/null 2>&1 &
  done
  sleep 12; won=("${TEST_ROOT}"/won.*(N))
  [[ ${#won} == 2 && "$(taken)" == 2 ]] && ok "12 starts at once: two get in (round $round)" || fail "race round $round: ${#won} got in"
  kill -9 ${(f)"$(for f in "$LOCK" "$LOCK".2; do h="$(_zai_slot_holder "$f")"; print -r -- "${h%%|*}"; done)"} 2>/dev/null; wait
done

(( failures == 0 )) || { print -ru2 -- "${failures} failure(s)"; exit 1; }
print "ok - z.ai background slot"
