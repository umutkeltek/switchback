#!/bin/zsh
set -euo pipefail
file="${0:A:h:h}/sb"
eval "$(awk '/^_take_invocation_overrides\(\) \{$/ {emit=1} /^sb_run\(\) \{$/ {emit=2} emit {print} emit==1 && /^\}$/ {emit=0} emit==2 && /^\}$/ && ++ends==2 {exit}' "$file")"
_valid_effort() { [[ "$1" == medium ]] }
_run_commandcode() {
  [[ "$SB_INVOKE_MODEL" == demo && "$SB_INVOKE_EFFORT" == medium ]]
  [[ "$#" == 11 && "$1" == api && "$2" == -- && "$3" == uv && "$4" == run ]]
  [[ "$5" == --with && "$6" == openai && "$7" == test.py && "$8" == --effort && "$9" == low ]]
  [[ "$argv[10]" == --lane-model && "$argv[11]" == other ]]
}
sb_run api --with commandcode --effort medium --lane-model demo -- uv run --with openai test.py --effort low --lane-model other
