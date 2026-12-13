#!/bin/zsh
# Live check for the 2026-06-18 report: "I start via switchback and the
# cloudflare warp was on and I turned off, now you are stucking with
# reconnecting which is a important topic".
#
# A Codex session started with `sb codex --mode tap` works a long task through
# the real Switchback tap. A proxy between the tap and the (fake) model service
# then drops every byte without closing anything, as when a VPN tunnel
# disappears under open connections; after the cut it serves new connections
# again while the old ones stay dead. The script timestamps Codex's own --json
# events and times how long the session needs, after the network is back, until
# Codex shows its next model answer (a new item or the end of the turn); it
# passes when the session finishes its task and that time is at most 60 s.
#
# Two moments are cut, each in its own run:
#   between  - while Codex runs a tool, so its next request goes onto the dead link
#   streaming - while the model's final answer is streaming
#
# Usage: zsh cli/tests/live/codex_network_recovery.zsh [between|streaming]
#   FAULT_LAB_CUT_SECONDS (default 30)   how long the network stays cut
#   FAULT_LAB_LIMIT_SECONDS (default 60) the recovery limit
#   FAULT_LAB_GIVE_UP_SECONDS (default 360) stop waiting this long after the restore
set -euo pipefail
source "${0:A:h}/fixture.zsh"

CUT_SECONDS="${FAULT_LAB_CUT_SECONDS:-30}"
LIMIT_SECONDS="${FAULT_LAB_LIMIT_SECONDS:-60}"
GIVE_UP_SECONDS="${FAULT_LAB_GIVE_UP_SECONDS:-360}"

if [[ "${1:-}" != --phase ]]; then
  phases=("$@")
  (( $# )) || phases=(between streaming)
  failed=0
  results=()
  for phase in "${phases[@]}"; do
    if line="$(zsh "${0:A}" --phase "$phase" | tee /dev/stderr | tail -1)"; then
      results+=("$line")
    else
      results+=("FAIL ${phase}: ${line:-no result}")
      failed=1
    fi
  done
  print
  print -l -- "${results[@]}"
  exit "$failed"
fi

phase="$2"
case "$phase" in
  between) steps=8 delay=3 stream=0 ;;
  streaming) steps=2 delay=1 stream=40 ;;
  *) lab_fail "unknown phase: $phase (between or streaming)" ;;
esac

cut_port="$(lab_pick_port)"
lab_setup separated "$cut_port"
trap lab_cleanup EXIT INT TERM
lab_account default aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa
cut_state="${LAB_TMP}/cut.state"
cut_log="${LAB_TMP}/logs/cut.jsonl"
print -r -- up > "$cut_state"
python3 -I "$LAB_PY" cutproxy "$cut_port" "127.0.0.1:${LAB_MOCK_PORT}" "$cut_state" "$cut_log" \
  > "${LAB_TMP}/logs/cut.out" 2>&1 &
LAB_PIDS+=($!)
lab_wait_port "$cut_port" "network cut proxy"

tag="net-${phase}"
lab_note "phase ${phase}: session ${tag}, ${steps} steps of ${delay}s, final answer streams ${stream}s; cut ${CUT_SECONDS}s"
(cd "${LAB_TMP}/work" && zsh "$LAB_SB" codex --mode tap --account default \
  exec --json --skip-git-repo-check "$(lab_prompt "$tag" "$steps" "$delay" "$stream")" \
  < /dev/null 2> "${LAB_TMP}/logs/${tag}.err" | python3 -I -u "$LAB_PY" stamp > "${LAB_TMP}/logs/${tag}.out"
  print -r -- "${pipestatus[1]}" > "${LAB_TMP}/session.rc") &
session_pid=$!

if [[ "$phase" == between ]]; then
  lab_wait_step "$tag" 2 60
  sleep 0.5
else
  lab_wait_step "$tag" "$steps" 60
  for i in {1..300}; do
    [[ "$(lab_json "$(lab_report "$tag")" requests)" -ge $((steps + 1)) ]] && break
    sleep 0.1
  done
  sleep 3
fi

print -r -- down > "$cut_state"
lab_note "  network cut"
sleep "$CUT_SECONDS"
print -r -- up > "$cut_state"
restored_at="$(python3 -I -c 'import time; print(time.time())')"
lab_note "  network back"

deadline=$(( $(date +%s) + GIVE_UP_SECONDS ))
while [[ ! -f "${LAB_TMP}/session.rc" ]] && (( $(date +%s) < deadline )); do
  sleep 1
done
if [[ ! -f "${LAB_TMP}/session.rc" ]]; then
  kill "$session_pid" 2>/dev/null || true
  print -r -- "FAIL ${phase}: the session was still stuck ${GIVE_UP_SECONDS}s after the network came back"
  exit 1
fi
session_rc="$(cat "${LAB_TMP}/session.rc")"

report="$(lab_report "$tag")"
recovery="$(python3 -I -c '
import json, sys
restored = float(sys.argv[2])
for line in open(sys.argv[1]):
    stamp, _, event = line.partition("\t")
    try:
        kind = json.loads(event).get("type", "")
    except ValueError:
        continue
    if float(stamp) > restored and (kind.startswith("item.") or kind == "turn.completed"):
        print(round(float(stamp) - restored, 1))
        break
else:
    print("none")
' "${LAB_TMP}/logs/${tag}.out" "$restored_at")"
reached="$(python3 -I -c '
import json, sys
report, restored = json.loads(sys.argv[1]), float(sys.argv[2])
after = [t for t in report["request_times"] if t > restored]
print(round(after[0] - restored, 1) if after else "none")
' "$report" "$restored_at")"
finished_after="$(python3 -I -c 'import os,sys,time; print(round(os.path.getmtime(sys.argv[1]) - float(sys.argv[2]), 1))' "${LAB_TMP}/session.rc" "$restored_at")"
lab_note "  codex exit ${session_rc}; after the network came back: first new request at the model ${reached}s, first answer in codex ${recovery}s, task done ${finished_after}s"

if (( session_rc != 0 )); then
  print -r -- "FAIL ${phase}: codex exited ${session_rc}: $(tail -3 "${LAB_TMP}/logs/${tag}.err" | tr '\n' ' ')"
  exit 1
fi
grep -q "LONGTASK_DONE tag=${tag} account=alpha" "${LAB_TMP}/logs/${tag}.out" \
  || { print -r -- "FAIL ${phase}: the session ended without its final answer"; exit 1; }
if [[ "$recovery" == none ]] || ! python3 -I -c 'import sys; sys.exit(0 if float(sys.argv[1]) <= float(sys.argv[2]) else 1)' "$recovery" "$LIMIT_SECONDS"; then
  print -r -- "FAIL ${phase}: recovered ${recovery}s after the network came back (limit ${LIMIT_SECONDS}s); cut ${CUT_SECONDS}s"
  exit 1
fi
print -r -- "PASS ${phase}: finished; recovered ${recovery}s after the network came back (limit ${LIMIT_SECONDS}s); cut ${CUT_SECONDS}s"
