#!/bin/zsh
# Live check for the 2026-06-18 report: "I was running codex sessions with
# different account then I start this session via sb cli and select tap and then
# select different account, somehow the other agent stop after a moment".
#
# For each session mode it runs a long Codex task (session A) through the tap,
# then starts more sessions through `sb codex --mode tap --account <other>` while
# A works, and proves:
#   - A finishes its whole task with exit 0 and its own final answer;
#   - every request A made carried A's sign-in, never another account's;
#   - the other sessions finish with their own sign-in (or, where the shared pool
#     must refuse them, they are refused and A is untouched);
#   - A's auth.json and ~/.codex/auth.json are byte-identical before and after.
#
# Real codex, the real tap wrapper and the real Switchback tap run in a throwaway
# HOME against a fake Responses API; no live sign-in or listener is touched.
# Usage: zsh cli/tests/live/codex_account_isolation.zsh   (about 2 minutes)
set -euo pipefail
source "${0:A:h}/fixture.zsh"

STEPS="${FAULT_LAB_STEPS:-10}"
DELAY="${FAULT_LAB_DELAY:-2}"
RESULTS=()

run_sb_session() {
  local tag="$1" account="$2" steps="$3" delay="$4"; shift 4
  (cd "${LAB_TMP}/work" && zsh "$LAB_SB" codex --mode tap --account "$account" "$@" \
    exec --skip-git-repo-check "$(lab_prompt "$tag" "$steps" "$delay")" \
    < /dev/null > "${LAB_TMP}/logs/${tag}.out" 2> "${LAB_TMP}/logs/${tag}.err")
}

run_bare_session() {
  local tag="$1" account="$2" steps="$3" delay="$4"
  (cd "${LAB_TMP}/work" && CODEX_HOME="$(lab_codex_home "$account")" codex-switchback-tap \
    exec --skip-git-repo-check "$(lab_prompt "$tag" "$steps" "$delay")" \
    < /dev/null > "${LAB_TMP}/logs/${tag}.out" 2> "${LAB_TMP}/logs/${tag}.err")
}

check_finished() {
  local tag="$1" account="$2" rc="$3" report label
  label="$(lab_account_label "$account")"
  report="$(lab_report "$tag")"
  (( rc == 0 )) || lab_fail "$tag exited $rc: $(tail -5 "${LAB_TMP}/logs/${tag}.err")"
  grep -q "LONGTASK_DONE tag=${tag} account=${label}" "${LAB_TMP}/logs/${tag}.out" \
    || lab_fail "$tag has no final answer of its own: $(tail -3 "${LAB_TMP}/logs/${tag}.out")"
  [[ "$(lab_json "$report" accounts_seen)" == "[\"${label}\"]" ]] \
    || lab_fail "$tag used sign-ins $(lab_json "$report" accounts_seen), expected only ${label}"
  print -r -- "$report"
}

if [[ "${1:-}" != --scenario ]]; then
  failed=0
  for spec in "live-setting separated sb beta gamma default" \
              "code-default shared sb default beta gamma:refused" \
              "outside-sb shared bare default beta default gamma"; do
    if zsh "${0:A}" --scenario ${=spec}; then
      RESULTS+=("PASS ${spec%% *}")
    else
      RESULTS+=("FAIL ${spec%% *}")
      failed=1
    fi
  done
  print
  print -r -- "codex_account_isolation: $(print -l -- "${RESULTS[@]}" | grep -c '^PASS') of ${#RESULTS} scenarios passed"
  print -l -- "${RESULTS[@]}"
  exit "$failed"
fi

# --scenario <name> <session-mode> <A-launch: sb|bare> <A-account> <other sessions...>
# each other session is "account" or "account:refused" (the shared pool must refuse it)
shift
name="$1" mode="$2" launch="$3" a_account="$4"
shift 4
lab_note "scenario ${name}: SB_SESSION_MODE=${mode}, A=${launch} ${a_account}, others: $*"
lab_setup "$mode"
trap lab_cleanup EXIT INT TERM
lab_account default aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa
lab_account beta bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb
lab_account gamma cccccccc-cccc-4ccc-8ccc-cccccccccccc
tag_a="${name}-A"
a_home="$(lab_codex_home "$a_account")"
a_before="$(lab_sha "${a_home}/auth.json")"
main_before="$(lab_sha "${HOME}/.codex/auth.json")"

if [[ "$launch" == bare ]]; then
  run_bare_session "$tag_a" "$a_account" "$STEPS" "$DELAY" &
else
  run_sb_session "$tag_a" "$a_account" "$STEPS" "$DELAY" &
fi
a_pid=$!
lab_wait_step "$tag_a" 2 60
lab_note "  A (${a_account}) is at step 2 of ${STEPS}; starting the other sessions through sb tap"

index=0
for other in "$@"; do
  index=$((index + 1))
  account="${other%%:*}"
  expect="${other#*:}"
  [[ "$expect" == "$other" ]] && expect=finish
  tag_o="${name}-O${index}"
  rc=0
  if [[ "$expect" == refused ]]; then
    run_sb_session "$tag_o" "$account" 1 0 --sessions shared || rc=$?
    (( rc != 0 )) || lab_fail "$tag_o (${account}, shared) should be refused while A holds the shared pool"
    grep -q "Shared Codex pool is already active" "${LAB_TMP}/logs/${tag_o}.err" \
      || lab_fail "$tag_o refused for another reason: $(tail -3 "${LAB_TMP}/logs/${tag_o}.err")"
    lab_note "  ${tag_o} (${account}, --sessions shared) refused as expected"
  else
    run_sb_session "$tag_o" "$account" 1 0 || rc=$?
    check_finished "$tag_o" "$account" "$rc" > /dev/null
    lab_note "  ${tag_o} (${account}) finished with its own sign-in"
  fi
  [[ "$(lab_sha "${a_home}/auth.json")" == "$a_before" ]] \
    || lab_fail "A's auth.json changed after starting ${tag_o} (${account})"
done

a_rc=0
wait "$a_pid" || a_rc=$?
report="$(check_finished "$tag_a" "$a_account" "$a_rc")"
[[ "$(lab_json "$report" steps_answered)" -ge "$STEPS" ]] || lab_fail "A stopped early: $report"
[[ "$(lab_sha "${a_home}/auth.json")" == "$a_before" ]] || lab_fail "A's auth.json changed"
[[ "$(lab_sha "${HOME}/.codex/auth.json")" == "$main_before" ]] || lab_fail "~/.codex/auth.json changed"
span="$(python3 -I -c 'import json,sys; t=json.loads(sys.argv[1])["request_times"]; print(round(t[-1]-t[0],1))' "$report")"
lab_note "  PASS: A finished all ${STEPS} steps in ${span}s using only $(lab_account_label "$a_account")'s sign-in; auth files unchanged"
