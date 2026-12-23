#!/bin/zsh
# With a review-hooks.json, a headless review run starts without --bare and with only those
# hooks. Every other run, and every run without that file, stays as it was.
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
unset SB_CLAUDE_REVIEW_HOOKS SB_CLAUDE_PROVIDER_BARE SB_CLAUDE_PROVIDER_MCP SB_CLAUDE_PROVIDER_SKILLS SB_CLAUDE_PROVIDER_WORKFLOWS SB_CLAUDE_PROVIDER_RICH
mkdir -p "$SB_STATE" "$SB_LANES"
print -r -- '{}' > "${SWITCHBACK_RUNTIME_ROOT}/manifest.json"
source "$SB"

NATIVE_CLAUDE="${TEST_ROOT}/claude"
print -r -- $'#!/bin/sh\nprintf "%s\\n" "$@"' > "$NATIVE_CLAUDE"
chmod +x "$NATIVE_CLAUDE"
CHOME="$(_claude_provider_home review-test)"
mkdir -p "$CHOME/projects/demo"
REVIEW_CHAT=aaaaaaaa-1111-4bbb-8ccc-dddddddddd01
BUILD_CHAT=aaaaaaaa-1111-4bbb-8ccc-dddddddddd02
print -r -- '{"type":"user","message":{"role":"user","content":"Act as the review sub-agent for this task. Read it."}}' > "$CHOME/projects/demo/$REVIEW_CHAT.jsonl"
print -r -- '{"type":"user","message":{"role":"user","content":"Fix the build. A note says: Act as the review sub-agent for this task."}}' > "$CHOME/projects/demo/$BUILD_CHAT.jsonl"
BIG_CHAT=aaaaaaaa-1111-4bbb-8ccc-dddddddddd04
{ cat "$CHOME/projects/demo/$REVIEW_CHAT.jsonl"; for _ in {1..6000}; do print -r -- '{"type":"assistant","message":{"role":"assistant","content":"a long review"}}'; done; } > "$CHOME/projects/demo/$BIG_CHAT.jsonl"

failures=0
launch() { ( _exec_claude_provider_mode review-test http://127.0.0.1:1 token m m m m high "" n d "$@" ) 2>/dev/null; }
bare() { local out; out="$(launch "$@")"; [[ "$out" == *"${@[-1]}"* ]] || return 2; [[ $'\n'"$out"$'\n' == *$'\n--bare\n'* ]]; }
expect() {
  local want="$1" name="$2" rc; shift 2
  bare "$@"; rc=$?
  if [[ "$want:$rc" == bare:0 || "$want:$rc" == hooks:1 ]]; then print -r -- "ok - $name"
  else print -ru2 -- "FAIL: $name (want $want, rc=$rc)"; (( failures++ )); fi
}

expect bare "no review-hooks.json: a review run is unchanged" -p "Act as the review sub-agent for this task."
print -r -- '{"model":"keep-me","hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"slow-lane-hook"}]}]}}' > "$CHOME/settings.json"
print -r -- '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"guard"}]}]}}' > "$CHOME/review-hooks.json"
expect hooks "role line" -p "Act as the review sub-agent for this task. Read x."
expect hooks "role line after the T3 prefix" -p '[T3 Code: the agent in T3 thread "a" sent this message, not the user.] Act as the review sub-agent for this task.'
expect hooks "one-off reviewer" -p "You are the one separate code reviewer for a change." --allowedTools Read
expect hooks "review only" --print $'\nReview only. Do not edit.'
expect hooks "a caller's --bare does not switch the hooks off" --bare -p "Act as the review sub-agent for this task."
expect hooks "resume of a review chat" -p --resume "$REVIEW_CHAT" "write the verdict now"
expect hooks "resume of a long review chat" -p --resume "$BIG_CHAT" "write the verdict now"
expect hooks "resume written with =" -p --resume="$REVIEW_CHAT" "write the verdict now"
expect bare "resume of a builder chat" -p --resume "$BUILD_CHAT" "go on"
expect bare "resume of an unknown chat" -p --resume aaaaaaaa-1111-4bbb-8ccc-dddddddddd03 "go on"
expect bare "builder" -p "Act as the implementation sub-agent for this task. Review only the plan."
expect bare "plain question" -p "Reply with the word OK only"
expect bare "interactive start" --model glm "Act as the review sub-agent for this task."

GEN="$CHOME/review-settings.generated.json"
[[ "$(launch -p "Review only.")" == *$'--settings\n'"$GEN"$'\n'* ]] && print -r -- "ok - a review run gets the generated settings" \
  || { print -ru2 -- "FAIL: settings file of a review run"; (( failures++ )); }
[[ "$(jq -r '[.model, .hooks.PreToolUse[].hooks[].command] | join(" ")' "$GEN")" == "keep-me guard" && "$(stat -c %a "$GEN" 2>/dev/null || stat -f %Lp "$GEN")" == 600 ]] \
  && print -r -- "ok - they keep the lane's settings and hold only the review hooks" || { print -ru2 -- "FAIL: generated settings"; (( failures++ )); }
[[ "$(launch -p "Build it")" == *$'--settings\n'"$CHOME/settings.json"$'\n'* && "$(<"$CHOME/settings.json")" == *slow-lane-hook* ]] \
  && print -r -- "ok - a builder keeps the lane's own settings file" || { print -ru2 -- "FAIL: builder settings"; (( failures++ )); }
print -r -- 'broken' > "$CHOME/review-hooks.json"
expect hooks "a broken review-hooks.json falls back to all hooks" -p "Review only."

(( failures == 0 )) && print -r -- "all passed" || exit 1
