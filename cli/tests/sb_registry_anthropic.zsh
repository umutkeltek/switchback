#!/bin/zsh
set -euo pipefail

ROOT="${0:A:h:h:h}"
REGISTRY="${1:-$ROOT/config/provider-registry.json}"

jq -e '
  def claude($id): [.models[] | select(.provider_id == "anthropic" and .model_id == $id)];
  def retired($id): [.deprecated[] | select(.model == $id and (.providers | index("anthropic")))];
  def current($id):
    claude($id) as $rows
    | ($rows | length == 1)
      and (retired($id) | length == 0)
      and ($rows[0] | .context_window == 1000000 and .limits.max_completion_tokens == 128000
        and .capabilities.adaptive_thinking and .determinism.temperature_supported == false)
      and (.by_model[$id] | any(.provider_id == "anthropic" and .source == "direct"
        and .input_micros_per_mtok == $rows[0].input_micros_per_mtok
        and .output_micros_per_mtok == $rows[0].output_micros_per_mtok));

  .counts.models == (.models | length)
  and (claude("claude-sonnet-4-5") | length == 1)
  and (retired("claude-sonnet-4-5") | length == 1
    and .[0].status == "retired" and (.[0].note | contains("claude-sonnet-5-5")))
  and current("claude-opus-5-6")
  and current("claude-sonnet-5-6")
  and current("claude-opus-5-5")
  and current("claude-sonnet-5-5")
  and current("claude-haiku-5-5")
  and current("claude-fable-5-2")
' "$REGISTRY" >/dev/null

print "ok - sb registry anthropic"
