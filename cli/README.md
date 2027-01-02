# `sb` — the Switchback control CLI

One front door for running your AI coding tools **through Switchback**, so every
request is observed in real time (traces + optional full bodies) while the tools
behave natively. Interactive menu (arrow keys) or plain subcommands.

```
sb                 # interactive menu: Run · Accounts · Settings · Observe · Relay
sb codex           # run Codex through your default mode (observed)
sb status          # relay / taps / accounts / trace counts
sb modes           # what each command does
sb verify native   # strict Codex/Claude native fidelity preflight
sb verify native --exercise large-payload --exercise stream --exercise websocket
sb native status   # Codex/Claude native readiness + fidelity guarantees
sb config get server.bind   # full live Switchback config, no --config needed
```

## 5-minute quickstart

Install the CLI, initialize the Switchback-owned runtime root, connect a provider lane, then launch the generated alias:

```sh
./cli/install.sh
switchback paths --json
sb connect zai --alias claudex
claudex
```

For a custom OpenAI-compatible provider, spell out its endpoint, key variable,
model, and client:

```sh
sb connect acme --openai-url https://api.acme.example/v1 --key-env ACME_API_KEY --model acme-code --alias acmex --agent codex
acmex
```

`sb connect` composes `sb lane add` + `sb lane key` + `sb modes generate`;
those commands remain the underlying plumbing for manual setup and automation.

### Capture headroom

`sb body headroom` reports the three free-space lines the capture controller
publishes for the capture disk:

- **Warn**: the smaller of 100 GB and 15 % of the disk (never below the resume
  line). Below it, capture still keeps every body; the report asks for space
  back, and this is the reclaim target (`required_free_bytes`).
- **Stop**: the larger of 10 GB and 2 % of the disk. Only below this line does
  capture discard bodies and keep metadata only.
- **Resume**: one and a half times the stop line. A stopped capture keeps full
  bodies again once free space is back at this line.

A late backup or a large amount of data that is not yet backed up is a warning.
It never makes capture discard bodies. An older engine publishes only its
thresholds; the report then derives the lines from those as before. A separate
SSD budget may require more free space; it does not change the capture
controller's rule.
OpenAI-compatible client examples use the body-capturing gateway tap. Replace
`switchback.example` in those templates with your local gateway host.

### Repair a native Claude vendor pin after self-update

Native Claude launches select the newest completed stable vendor version, even
when an older executable remains installed. The launcher, installer and capture
repair check share this selection rule. To refresh the saved pin and provenance:

```sh
SWITCHBACK_RUNTIME_ROOT="$HOME/.switchback" \
  SB_INSTALL_NATIVE_CLAUDE_ONLY=1 ./cli/install.sh
```

This requires an existing Switchback-owned runtime and native provenance. It
refreshes only the entrypoint, executable pin, and provenance, using the same
ownership checks as a full install. A vendor update that replaces the public
wrapper with a symlink into its version directory is repairable; an unrelated
symlink or edited wrapper is refused. The enrolled capture repair cycle detects
both replaced wrappers and stale pins and calls this installer.

Set `SB_NATIVE_CLAUDE_BIN` to select a specific executable. This records an
explicit pin, which launches and subsequent repairs preserve. If that executable
disappears, the launch refuses and names the repair input instead of silently
changing a deliberate version choice. Ordinary installations follow stable
versions; partial downloads, non-executable files and writable-by-others files
are excluded.

The mode does not build or replace the engine, refresh service binaries, rewrite
profiles/configuration, or restart running sessions. It cannot be combined with
`SB_INSTALL_ENGINE_ONLY`. Verify the result with `sb capture doctor --json`;
capture health is a separate check from native entrypoint provenance.

A source checkout linked to an installed runtime resolves that link before
selecting account folders. Native credential lookup therefore uses the same
folder path as the installed CLI; switching accounts never requires moving or
recreating the saved login.

## Quick start (clone → green)

```sh
./cli/install.sh                                  # builds the binary, initializes .switchback, links commands
export OPENROUTER_API_KEY=...                      # scout/opencode/pi lanes (taps need NO key)
switchback serve &                                  # uses the owned runtime config by default
sb doctor                                          # ✓ relay · ✓ taps · ✓ tools · ✓ catalog
sb                                                 # interactive menu
```

`install.sh` installs the current binary into the runtime's `bin/` directory and
keeps the repository's `.switchback/` tree as the local data authority. It seeds
only missing files, creates a `runtime-manifest@1`, and leaves existing secrets,
profiles, configs, and capture evidence untouched. Inspect the layout with
`switchback paths --json`. `~/.config/switchback` is only a compatibility link;
set `SWITCHBACK_RUNTIME_ROOT` to place the owned root elsewhere.

Every install writes `bin/install-provenance.json` with the installed engine's
version, source commit/path, installed path, and SHA-256. Existing legacy data
can be reviewed with `switchback setup migrate --from-current --dry-run` and
copied with `--apply`; sources are preserved and conflicts are skipped. On
macOS, `switchback setup launch-agent --plan` previews the user service, while
`--apply` backs up and writes the plist without loading or restarting it.

On macOS, full installs, engine-only installs and capture upgrades sign a
staged copy of each unsigned or ad hoc Mach-O engine with the identifier
`dev.switchback.cli`. Service copies inherit the signed bytes. The Cargo
output and any supplied binary stay unchanged. An engine with a certificate
must already verify with that identifier. The installer keeps its signature.
Ad hoc signing fixes the identifier, but the code hash can still change.
Check the installed file with `codesign -dv --verbose=4` and `codesign -d -r-`.

## Mode Taxonomy

Use `sb modes` and `sb lane list` as the live explanation. There is one front door: `sb`. Thin shortcut wrappers call back into it.

| Mode | Path | Use |
|---|---|---|
| subscription/tap | native client -> Switchback tap -> Headroom `127.0.0.1:8787` -> vendor | Everyday `codex` / `claude` with observation and native behavior. |
| native | native client -> vendor | Escape hatch: `codex-native` / `claude-native`. |
| free/gateway | client -> Switchback `:18765` -> route `scout/code` or `scout/chat` | Spend-aware work: OpenRouter free first, then NVIDIA-hosted/build, then DeepSeek/z.ai fallbacks. |
| coding-plan lane | client -> Switchback lane for a named provider | z.ai and similar subscriptions. Codex uses engine Responses->Chat; Claude uses verbatim Anthropic tap when available. |
| generated provider mode | generated wrapper -> `sb run <client> --with <provider>` | Provider modes are derived from lane/provider facts instead of hand-maintained per-tool scripts. |
| local/LM Studio | client -> Switchback `:18765` -> `local/mac-code` / `local/mac-fast` -> `127.0.0.1:1234` | Local model experiments without another routing surface. |

LM Studio is live runtime state, not a static registry row. `sb local current --json` asks the configured `mac` provider's `/v1/models`, compares served model ids with `local/mac-code` and `local/mac-fast`, and returns `loaded`/`stale` route status plus a suggested `sb local use <slot> <served-id> --reload` fix. `sb local served --json` is the same agent-friendly status surface. `sb local use` first refuses identifiers LM Studio is not currently serving, then changes only the selected route's dotted `targets` value. The validated config write is atomic; without `--reload`, active sessions keep the previous snapshot. The command preserves and prints the full previous targets JSON array plus an exact `sb local restore` command. Restore resolves `local/mac-code` or `local/mac-fast` again when it runs, so a registry reorder cannot redirect the rollback to another route.

Current defaults: `codex` and `claude` are observed tap modes through Headroom. z.ai Claude mode uses the Headroom Anthropic tap on `127.0.0.1:8787`; z.ai Codex mode uses the direct OpenAI-compatible Switchback route because Headroom is running as an Anthropic proxy. Codex provider modes inherit `SB_CODEX_EFFORT` (`xhigh` by default). Claude provider modes seed provider-specific Claude Code settings only when missing, so `/model` and `/effort` remain usable inside Claude Code.

### Source-defined launch-profile harnesses

`config/launch-profiles.example.json` is the tracked example for the private
`switchback/launch-profiles@1` authority; `config/launch-profiles.schema.json`
describes the accepted document shape. Harness kinds are distinct contracts:
`claude-code`, `codex`, `prime-agent`, `omp`, `qwen-code`, and
`deepseek-harness`. Unknown kinds fail closed.

The direct headless renderers are deliberately narrower than Claude Code and
Prime-Agent:

- **OMP** executes `omp` with an isolated `PI_CODING_AGENT_DIR`, generated
  `models.yml`, explicit cwd, provider/model, text output, and
  `always-ask` approval. It never receives Prime flags or invented MCP flags.
- **Qwen Code** executes `qwen` in the caller's process cwd with `--prompt`,
  `stream-json`, `--approval-mode=default`, and `--safe-mode`. Its isolated
  `QWEN_HOME/settings.json` owns provider and capture headers. Hooks, skills,
  and MCP stay disabled; MCP cannot be claimed until that profile artifact
  carries concrete server definitions.
- **DeepSeek Harness** executes `dsh --profile headless`, redirects only through
  `DEEPSEEK_BASE_URL`, and pins `DSH_PERMISSION_MODE=workspace-write`. DSH
  0.1.x has no model or structured-output flag, so the renderer accepts only
  the shipped `deepseek-v4-flash` headless model and requires the exact
  unprefixed route `deepseek-v4-flash`. It records the pre-1.0 adopt-later
  warning rather than inventing flags or capability claims.

All three require `segmented_full_wire`, a matched OpenAI-compatible Switchback
tap other than bare `:18765`, and `capture_bodies: true` on that tap. A direct
profile also declares `client_credential_ref`: the gateway client key its
wrapper presents locally. This must be distinct from the provider lane's
upstream `credential_ref`; provider secrets are never forwarded through the
tap. Wrappers stamp profile, provider, model, capture endpoint/policy,
permission, workspace, output, and expected executable/version facts.
List/plan/conformance publish the canonical Compound identity in `harness`
(`oh_my_pi`, `qwen_code`, or `deepseek_harness`) and retain the renderer enum in
`harness_kind`. `sb profile doctor` checks the materialized artifacts, capture
binding/body posture, and, for a live doctor, the pinned executable version.

Plan before changing live state, then apply each intended profile explicitly:

```sh
sb profile plan omp-qwen --json
sb profile plan qwen-code-qwen --json
sb profile plan dsh-deepseek --json
# After reviewing every artifact path and capture endpoint:
sb profile apply omp-qwen --json
sb profile apply qwen-code-qwen --json
sb profile apply dsh-deepseek --json
```

### Claude provider customizations

Claude provider modes (`claude-lmstudio`, `claude-zai`, `claude-neuralwatt`, etc.) default to isolated `--bare` mode. That keeps provider auth/base URL hermetic and avoids normal Claude user settings, OAuth/keychain preflight, hooks, plugins, skills, and MCP from hijacking local/provider routes.

One exception, off by default: put a `review-hooks.json` (`{"hooks": {...}}`) in the lane's provider profile, and a headless review run (`-p` with a prompt that opens as a review task, or `--resume` of such a chat) starts without `--bare` and with only those hooks, so a hook can refuse commands to a reviewer. A prompt given only on stdin is not seen by this check.

Opt into customizations explicitly:

```sh
claude-lmstudio --mcp # stay bare, pass the user-scope MCP servers of ~/.claude.json
claude-lmstudio --mcp=context7,gbrain # explicit selected on-demand MCPs
claude-lmstudio --mcp=all # full Claude on-demand MCP catalog; heavier
claude-lmstudio --skills # load user skills from isolated provider profile
claude-lmstudio --mcp --skills # generated MCP config + user skills
claude-lmstudio --rich # generated MCP config + user skills/commands/agents links
sb profile apply claude-zai-full # materialize the authority-owned wrapper for claude-zai --rich
claude-zai-full
claude-nvidia-build-full # wrapper for claude-nvidia-build --rich
claude-openrouter-free-full # wrapper for claude-openrouter-free --rich
```

`--mcp` writes an isolated provider config at `${SWITCHBACK_RUNTIME_ROOT}/config/claude/_providers/<provider>/switchback-mcp.generated.json` and passes it with `--strict-mcp-config`. Bare `--mcp` (and `--rich`) passes the one owner list: the user-scope `mcpServers` of `~/.claude.json`, the same list saved accounts get. Server definitions are copied as they are; an env reference such as `${NAME}` is not expanded into the file. An explicit `--mcp=name1,name2`, `--mcp=all` (what `mcp_mode: all` profiles pass) or `--mcp=legacy` still reads `~/.claude/mcp-on-demand.json` (or `~/.claude/.mcp.json`). When that file is missing or unreadable, `all` and `legacy` get the whole owner list, a name list gets only the requested names the owner list has (none: no `--mcp-config` at all), and one warning line names the missing path; a lane never starts with an empty strict list or with servers it did not ask for because a source went missing.

`--skills`/`--rich` use the provider profile as Claude's `user` setting source (`CLAUDE_CONFIG_DIR=${SWITCHBACK_RUNTIME_ROOT}/config/claude/_providers/...`), not normal `~/.claude/settings.json`. This is intentionally heavier than default bare mode; local models may take longer because skill context is real prompt context.

Useful commands:

```sh
sb modes
sb lane list
sb local current --json
sb codex --mode free
sb claude --mode free
sb codex --provider zai
sb claude --provider zai
sb codex-opencode-go --fast
sb codex-lmstudio --fast
sb run codex --with zai
sb modes generate --repo
```

## Body evidence hierarchy

Switchback keeps the evidence layers separate:

- Raw evidence: protected local body blobs/index under `.switchback/state/body` plus `tap-bodies.jsonl` pointer rows.
- Readable artifact: `sb body audit latest --client claude` or `sb body audit <request_id>` writes a per-request Markdown bundle.
- JSON output changes stdout only; it still writes the audit bundle and metrics. Use an explicit `--out` destination when automation needs a known artifact path.
- Metrics row: every audit appends `.switchback/state/metrics/requests.jsonl` and refreshes `metrics/daily/YYYY-MM-DD.json`.
- Decision surface: the audit Markdown lists the largest context eaters and suggested cuts.
- Outcome loop: `sb body brief daily` or `sb body brief weekly` summarizes whether cost/latency/failure patterns improved.

Useful commands:

```sh
sb capture doctor
sb body audit latest --client claude
sb body audit <request_id> --format json
sb body brief daily
# Set this to the Switchback scout listener origin, without a trailing `/v1`.
export SWITCHBACK_SCOUT_URL="<switchback-scout-url>"
open "${SWITCHBACK_SCOUT_URL%/}/requests/<request_id>"
```

## Capture backup, proof, and reclaim

Sealed capture can continue during a backup. If a new segment arrives after the
last plan refresh and native receipt acceptance refuses the exact set, the
transfer retries only a larger segment set in the same unaccepted generation.
It transfers and verifies the added segments before submitting a fresh receipt.
The operation stops after eight passes; generation changes, unrelated custody
errors, and refusals without new segments remain failures. Failed receipts never
authorize reclaim.


`sb capture doctor` reads recent messages from the current Mode D body index
(`body/index-v2.sqlite`). It consults a legacy index only when the current index
is absent, using the same precedence as the body store. A broken current index
does not fall back to historical captures and make them appear current.

Switchback owns capture policy, local capture state, backup plans and receipts,
healing, restore, and reclaim. Compound may consume Switchback's non-secret
profile-conformance projection and record governed execution receipts; it does
not decide capture policy or certify storage independently.

The transfer tool has no machine-specific destination defaults. Set both
destination variables explicitly:

```sh
export SWITCHBACK_BACKUP_REMOTE='<ssh-host>'
export SWITCHBACK_BACKUP_REMOTE_ROOT='/mnt/<pool>/<dataset>/switchback-capture'

bun cli/switchback-capture-backup.ts --plan
bun cli/switchback-capture-backup.ts --verify-only
bun cli/switchback-capture-backup.ts
```

`SWITCHBACK_BACKUP_REMOTE_ROOT` must be an absolute `/mnt/...` path. Transfer
stages each artifact, promotes it atomically, re-verifies its checksum on the
remote, and only then submits the receipt to Switchback.

During migration from the legacy SQLite body index, the plan reports
`v2_index_missing_or_legacy_index_active` for the active legacy index and blob
archive. This is a typed, non-fatal blocker: sealed v2 segments and a frozen
legacy JSONL can still be transferred, while `legacy_complete` remains false
and `legacy_blockers` stays visible. Restart capture writers onto the v2 index
before attempting to prove the legacy index/blob tree complete.

Local reclaim is off by default. It requires
`SWITCHBACK_BACKUP_RECLAIM=1` (and optionally
`SWITCHBACK_BACKUP_KEEP_DAYS`, default `14`) plus matching remote checksum
proof. Do not delete the legacy JSONL, legacy index, or blob archive until
Switchback accepts exact remote receipts for the frozen artifacts.

## Provider lanes (third-party coding plans)

Run Codex / Claude Code on **any** provider's coding plan (z.ai GLM, etc.), observed,
without hand-editing config. `sb` surfaces the engine's own provider/vault/setup tools
and adds a thin lane layer on top:

### NeuralWatt

NeuralWatt is OpenAI-compatible (`https://api.neuralwatt.com/v1`) rather than
Anthropic-wire. Use the lane preset instead of Claude Code Router:

```sh
sb lane add neuralwatt
sb lane key neuralwatt
codex-neuralwatt
codex-neuralwatt --fast
codex-neuralwatt --kimi-code
codex-neuralwatt --qwen-fast
claude-neuralwatt
sb run codex --with neuralwatt
sb run claude --with neuralwatt
```

`claude-neuralwatt` uses the Switchback gateway route, not a verbatim Anthropic
tap. Run `sb neuralwatt-models` for aliases. Current shortcuts include `--glm`,
`--fast`, `--short`, `--kimi`, `--kimi-2.6`, `--kimi-code`, `--qwen`,
`--qwen-fast`, `--qwen397`, and `--qwen397-fast`; each maps to a
`neuralwatt/<model-id>` route in Switchback.

### NVIDIA Build

NVIDIA Build is OpenAI-compatible at `https://integrate.api.nvidia.com/v1`.
Use named free route groups for daily execution instead of remembering raw model
IDs:

```sh
codex-nvidia-build --code
codex-nvidia-build --minimax-m3-direct
claude-nvidia-build --long --rich
sb nvidia-build-models
sb run codex --with nvidia-build --multimodal
```

Routes are named `nvidia/free-code`, `nvidia/free-chat`,
`nvidia/free-long-context`, and `nvidia/free-multimodal`. The curated set
includes MiniMax M3, DeepSeek V4 Flash/Pro, GLM 5.1, Step 3.7 Flash, GPT-OSS,
and Nemotron free endpoints. Treat account rate limits such as 40 RPM as
measured policy, not doctrine; route probes should confirm current behavior
before relying on unattended batches.

### OpenRouter Free

OpenRouter free mode is separate from NVIDIA Build even when OpenRouter hosts
NVIDIA models. Use it when the free OpenRouter pool is enough and you want
Switchback to stay observed:

```sh
codex-openrouter-free --code
codex-openrouter-free --router
claude-openrouter-free --multimodal --skills
sb openrouter-free-models
sb run claude --with openrouter-free --chat --mcp=gbrain
```

Routes are named `openrouter/free-code`, `openrouter/free-chat`,
`openrouter/free-long-context`, and `openrouter/free-multimodal`, with
`openrouter/openrouter/free` left as the broad fallback router.

### Adaptive registry

Switchback's provider registry lives at `config/provider-registry.json`.
The live config points `server.cost_map` at that file, so adaptive scoring can
use provider/model cost policy tags (`free`, `promo`, `aggregator`) instead
of raw fallback order alone. The same registry now also carries model
capability, architecture, limit, benchmark, determinism, provenance, and probe
receipt fields. Declared provider facts are useful for routing; they are not
certification until a Switchback probe writes a verification receipt.

```sh
sb registry
sb registry providers nvidia
sb registry costs openrouter
sb registry capabilities openrouter
sb registry benchmarks nemotron
sb registry model qwen/qwen3-coder:free
sb registry score long_context nvidia
sb registry score judge --limit 10
sb registry refresh --check-drift
sb registry refresh --source openrouter --source nvidia --apply
sb registry refresh --source cerebras --cerebras-json FILE --check-drift
sb registry refresh --source groq --groq-json FILE --check-drift
sb registry probe --model nvidia/minimaxai/minimax-m3 --all --apply
bun tools/enrich-provider-registry.ts --fetch --apply
bun tools/enrich-provider-registry.ts --check
```

Current registry v2 seed ingests all OpenRouter free models from the public
Models API and attaches public per-model benchmark objects when available.
NVIDIA Build membership comes from the public `/v1/models` list; selected
NVIDIA rows also carry official model-card/blog facts such as MiniMax M3
benchmarks and Nemotron Ultra MoE/1M-context facts. Keep route groups curated:
the registry may know a model exists without making it a default lane.
Use `sb registry probe` to turn declared facts into local Switchback receipts
under `verification.probes`; receipts store metadata only, not prompt/response
bodies. Use `sb registry score <job-class> [filter]` for read-only operator
ranking from cost, declared capabilities, probe/catalog/provenance freshness,
benchmark hints, and route policy. This is not router-core mutation; promote
separately. The full intake SOP is `tools/README.md`.

`sb registry refresh` is the provider-adapter refresh gate. It fetches or
reads OpenRouter/NVIDIA catalogs plus explicitly requested independent
catalogs such as Cerebras and Groq, delegates enrichment to
`tools/enrich-provider-registry.ts`, compares candidate registry against
current registry, and writes an enrichment-run receipt under
`${SWITCHBACK_RUNTIME_ROOT}/state/registry/enrichment-runs` unless `--no-receipt`
is set. Timestamp-only catalog refreshes are receipt metadata, not drift;
drift means membership, price, context, capability, architecture, benchmark,
or catalog-presence facts changed.

Adaptive API callers can request:

```text
auto/extract        cheap/free extraction and classification
auto/large-context  long-context pool, Nemotron Ultra/Super first
auto/judge          DeepSeek V4 Pro first, free Nemotron/OpenRouter as tripwire
```

Free models can execute or raise objections, but they still do not certify.

### Switchback as API provider

Switchback's scout gateway is OpenAI-compatible at
`${SWITCHBACK_SCOUT_URL%/}/v1`, where `SWITCHBACK_SCOUT_URL` is the configured
scout listener origin. Any worker that accepts OpenAI SDK settings can use
Switchback as its provider by setting `base_url` to that gateway, `api_key` to
the local Switchback scout key, and `model` to a Switchback route/model name
such as `auto/extract`, `auto/judge`, `nvidia/minimaxai/minimax-m3`, or
`neuralwatt/glm-5.2`.

```sh
export SWITCHBACK_SCOUT_URL="<switchback-scout-url>"
curl "${SWITCHBACK_SCOUT_URL%/}/v1/chat/completions" \
  -H "Authorization: Bearer ${SWITCHBACK_SCOUT_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"neuralwatt/glm-5.2","messages":[{"role":"user","content":"Reply OK"}]}'
```

NeuralWatt rows are generated into the same provider registry with token prices, cached-input prices, context windows, feature badges, and rolling energy metadata. Inspect them with `sb registry providers neuralwatt`, `sb registry capabilities neuralwatt`, `sb registry model neuralwatt/glm-5.2`, and `sb registry score code_patch neuralwatt`.

### Command Code GOAT

Use one [Command Code provider key](https://commandcode.ai/docs/provider) with each native client. Run the first command in a terminal for a hidden prompt, or supply `CMD_API_KEY` through your secret manager.

```sh
sb connect commandcode
sb doctor commandcode
sb limits --provider commandcode --refresh
sb run opencode --with commandcode
sb run codex --with commandcode
sb run claude --with commandcode
```

Each client starts with `deepseek/deepseek-v4.1-flash` at high effort. This is a rolling alias. Discover IDs for a given client, save that client's choice, or override just one invocation.

```sh
sb connect commandcode --agent opencode --models
sb connect commandcode --agent opencode --model deepseek/deepseek-v4.1-flash --effort medium
sb run opencode --with commandcode --effort high --lane-model deepseek/deepseek-v4.1-flash
```

`sb doctor commandcode` checks the subscription and verifies each saved model against the live catalog without sending a prompt. Switchback saves choices in the provider lane and keeps the key in its runtime under `config/commandcode.key` with owner-only access. Use `sb connect commandcode --replace-key` to validate and install a replacement. The clients use the provider directly with native session headers. OpenCode runs in isolation so an existing service cannot select another subscription.

For a trusted OpenAI-compatible program, run `sb run api --with commandcode -- python3 my_client.py`. The child receives `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `CMD_API_KEY`, `OPENAI_MODEL`, `COMMANDCODE_EFFORT` and `COMMANDCODE_SESSION_ID`. Pass the model and supported effort fields to the SDK. Send `CommandCode-Session-Id` with the same value throughout a conversation and a new value for each new conversation. Supply `COMMANDCODE_SESSION_ID` when resuming one. Put all client options after `--`.

Launch checks require active GOAT, room in both rolling windows, a positive subscription balance and zero purchased credits. The check runs before launch. It cannot cap a running third-party client. The billing API reports the remaining monthly credits directly. Model discounts and promotions can change the amount of work they buy.

### OpenCode Go

OpenCode Go is an official API-backed subscription. The GLM/Kimi/DeepSeek/MiMo
family is OpenAI-compatible at `https://opencode.ai/zen/go/v1`, so Codex and
Claude use Switchback gateway routes such as `opencode-go/glm-5.2`.

```sh
sb lane add opencode-go
sb lane key opencode-go
sb modes generate --repo
codex-opencode-go
codex-opencode-go --fast
claude-opencode-go --kimi-code
opencode-go --fast
```

`opencode-go` uses OpenCode's native provider selector directly. MiniMax/Qwen
OpenCode Go models are Anthropic-message models; expose those only after adding
a per-model wire map.

```sh
sb lane add zai                    # preset: z.ai GLM Coding Plan (fills URLs + model)
sb lane add NAME \                 # any other provider, fully generic:
   --anthropic-url https://api.acme.ai/anthropic \
   --openai-url    https://api.acme.ai/v1 \
   --key-env ACME_API_KEY --model acme-coder [--fast-model acme-mini]
sb lane key zai                    # set the provider key (clipboard · --stdin · hidden prompt)
sb lane list                       # lanes + endpoints + key presence
sb lane doctor                     # engine lane contract (switchback lane doctor)
sb lane rm zai

sb claude --provider zai [args]    # Claude Code → verbatim Anthropic tap → provider
sb codex  --provider zai [args]    # Codex → engine (Responses→Chat) → provider
```

**z.ai start rule.** The z.ai coding plan caps how many requests run at once on one key
(HTTP 429, error 1302). Every z.ai worker, whichever wrapper started it, takes one of
`SB_ZAI_SLOTS` slots (default 2) and holds it until it exits. A slot is a lock file:
`$SB_STATE/zai-background.lock`, then `.2`, `.3`. When every slot is taken, a *background*
run (Claude with `-p`/`--print`, Codex `exec`/`e`/`review`) waits in line up to
`SB_ZAI_BG_WAIT` seconds (default 3600; a caller's own timeout ends it sooner), then exits
75. Any other start is refused at once with the reason and exit 75. A new worker is also
refused at 90% of the week or `SB_ZAI_MAX_USED_PCT` (default 50%) of the 5-hour window.
With another worker running, the 5-hour ceiling drops to 20% if higher. Resumes need
both windows below 100%. An unreadable limit warns and leaves the other check in force.
A server that carries many chats asks per chat with `sb zai-slot hold`. Set
`SB_ZAI_BG_GATE=0` to turn the rule off or `SB_ZAI_BG_LOCK` to move the lock files.

Two transports, picked automatically per agent:

- **Claude Code** speaks Anthropic Messages and most coding plans expose an Anthropic
  endpoint, so `sb lane` wires a **verbatim tap** (`server.taps`) — the request is
  forwarded unmodified (what subscription plans require). Key lives client-side (`sb.env`/env).
- **Codex** speaks only the Responses API now, while coding endpoints are OpenAI Chat
  Completions — so `sb lane` adds an **engine provider + route** (`switchback provider add`)
  and Codex points at the engine, which translates Responses→Chat. Key lives
  engine-side through env loaded from `${SWITCHBACK_RUNTIME_ROOT}/config/sb.env`; use the
  vault only for an explicitly approved Keychain-backed setup.

Everything is idempotent: re-running `sb lane add` reuses existing taps/providers and only
writes config when something actually changed. The underlying engine commands are also
available directly: `sb provider …`, `sb vault …`, `sb setup native …`.

## Multi-account (Codex)

Each ChatGPT account has its own login profile, and you switch between them without
the codex-multi-auth juggling:

```sh
sb login codex --account work        # browser login into a separate profile
sb codex --account work              # run as that account
sb accounts                          # list Codex accounts + Claude profiles
```

### Session mode — shared (default) vs separated

Codex binds sessions to `CODEX_HOME`, not to the account credential. **Native Codex
already works the "shared" way** — one `~/.codex`, one session pool, one active
`auth.json`; switching accounts means re-logging-in in place. `sb` mirrors that and
adds a credential registry so you don't have to re-login each time. `sb settings →
Session mode`, or `--sessions` per run:

| `SB_SESSION_MODE` | Behaviour |
|---|---|
| **shared** (default) | native-safe default: the `default` account uses your `~/.codex` pool; named accounts auto-use separated `CODEX_HOME` unless you explicitly pass `--sessions shared` |
| **separated** | strict isolation: each account = its own `CODEX_HOME` → isolated auth + sessions |

Shared mode keeps a credential **registry** (`${SWITCHBACK_RUNTIME_ROOT}/config/codex-auth/`) with
timestamped backups, and saves refreshed tokens back per account so refresh keeps
working. In shared mode `~/.codex/auth.json` reflects the **last-used** account — see
it with `sb sessions status`, restore the default with `sb sessions reset`.
Because the native `~/.codex` pool has only one live `auth.json`, explicit shared
mode is single-active-account for concurrent work: `sb` refuses to start a
different-account shared run while another shared Codex run is active. Named
accounts are auto-separated by default, so concurrent agents do not collide unless
you deliberately opt into the shared pool.

```sh
sb sessions status                     # mode + live credential + active shared runs
sb codex --account work                     # auto-separated named account
sb codex --sessions shared --account work   # deliberate shared-pool run as 'work'
sb sessions reset                      # put the default account back in ~/.codex
```

In separated mode, sessions are stored per account, so **resume is per account**:

```sh
sb codex --account work resume --last                  # most recent
sb codex resume --all --include-non-interactive        # absolutely everything
# or inside the Codex TUI: /resume
```

> **Codex hides resume sessions two ways:** by current folder (`--all` disables it)
> **and** by excluding non-interactive/`codex exec` sessions
> (`--include-non-interactive` re-includes them). If the picker looks empty, your
> sessions are under another folder or were non-interactive. The menu's resume step
> offers **EVERYTHING** (both flags), all-folders-interactive, and this-folder.
>
> Note: `codex resume` only sees **Codex** sessions. Claude Code keeps its own
> history under its active Claude config directory: `~/.claude/projects/` for the
> default account, or `${SWITCHBACK_RUNTIME_ROOT}/config/claude/NAME/projects/` for a named
> profile. Resume those with Claude (`sb claude --account NAME --resume`), not Codex.

The tap never stores your credentials — your own client holds and refreshes them;
the tap only forwards and observes. (Gateway-side multi-account with automatic
failover, for the relay path, is a planned addition.)

## Manual Claude profiles

Use `sb limits` (also `sb account usage`) for the account usage view:

```sh
sb limits                            # saved usage, no provider refresh
sb limits --refresh                  # refresh native slots and configured provider sources
sb limits --provider claude --refresh # all isolated Claude accounts
sb limits --provider claude --slot seat1 --refresh
sb limits --json                     # the same observations for agents
```

The report retains provider, slot, identity, each usage window, used/remaining
percentage, reset timestamp/countdown, sample timestamp and freshness. Native
Claude refresh uses its own `/usage` command in each isolated profile; native
Codex uses app-server account/rate-limit reads for enrolled slots and the active
default account.

A Claude browser sign-in ends after a while; a key made with `claude setup-token`
lasts longer but `/usage` gives no limits with it. When a slot's sign-in reading
fails or is older than the 15-minute trust window, and a key is configured for that
slot, the collector first checks for a current signed-in default profile with
the same account and organization. Only refreshes may run its native `/usage`
command. The collector verifies the identity again and checks the usage
snapshot belongs to that account. Results retain their own timestamps and
model-scoped weeks under the existing slot, marked `usage_profile: default`.
A read without refresh only returns the published observation. If that lookup
also fails, the refresh makes one small call on the cheapest model with the key in an
empty settings folder and reads the 5-hour and weekly windows from its
`rate_limit_event`. Such a row has source `native/claude-key`. A limit reply is a
reading (no room until the reset), not an error. The key call shows no
model-scoped week (for example Fable), so that window stays unknown, never 0.
Keys are configured outside the repository in `<runtime>/config/claude-usage-keys.json`
(or the file named by `SB_CLAUDE_USAGE_KEYS`):
`{"schema": "switchback/claude-usage-keys@1", "slots": {"<slot>": "/absolute/key/file"}}`.
A key file must be a regular file owned by the user with mode 600; its value is
passed only to the vendor CLI and never stored or printed. Optional
`SB_CLAUDE_KEY_USAGE_MODEL` overrides the model (default `haiku`).

ZAI and MiniMax quota now comes directly from their HTTPS quota APIs using the
existing configured env credential references. Each provider account stays separate;
no account is selected or switched by an observation. Route aliases with the
same provider, credential value and region share one subscription observation. `ZAI_API_KEY` and
`MINIMAX_API_KEY` assignments already loaded from runtime `sb.env` are exported only
for `sb limits` / `sb account usage`. Legacy `Z_AI_API_KEY` is accepted only for the
unconfigured ZAI fallback. Custom account env names must already be exported.
Optional `SB_ZAI_USAGE_REGION` / `SB_MINIMAX_USAGE_REGION` accept `global` or `cn`;
otherwise the configured provider host selects the region. Requests use fixed
provider hosts with TLS and reject redirects. Tokens remain in process memory;
the cache stores only an opaque credential revision and the nonsecret reference.
ZAI MCP/tool quota is scoped separately from generation quota.
MiniMax reset times require explicit epoch end timestamps. Untyped relative
durations leave reset times unavailable while preserving measured usage.

For a menu bar launch without shell variables, put a plain, unexported
`OPENROUTER_API_KEY` assignment in the private runtime `config/sb.env` (mode 600).
The limits command exports it to the collector. An update to that key invalidates
the old balance until a successful refresh.

Optional runtime `config/usage.json` settings apply to limits only. For example,
`{"disabled_direct_slots":["provider--configured"],"watch_providers":["grok"]}`
skips the exact direct slot from `sb limits --json` while retaining its cached
observation and credentials. Remove the slot from the list to resume collection.
A watched provider without a collector appears under “No reading” and never
adds capacity or schedules a probe. These settings leave gateway routes intact.

Vault/inline/native-file credentials are explicit unsupported sources on this
Python observation path; their owning stores are never copied or imported.
Other providers retain an explicit CodexBar compatibility bridge: Codex uses
`cli`, OpenCode Go uses `web`, OpenCode uses `auto`, and API-capable providers use `api`.
Go's CodexBar local source is identified as a local spend estimate and its
hardcoded quota percentages are omitted. Real Go quota and Zen balance require
the existing owner's website session; an API key alone cannot supply them.
Go quota and Zen prepaid balance are separate service rows. `--provider opencodego`
shows quota; `--provider opencodezen` (alias `opencode-zen`) shows balance; an
unfiltered report shows both. They share one underlying Go collector/cache.
Zen is rebuilt from the typed balance in that observation, using the balance's
own timestamp. Missing optional balance remains unavailable; retained failed
readings keep their original timestamps. A zero USD balance is an actual reading.
Configured account/workspace references are labels, not verified vendor identity.
The nonsecret `collector_observation` projection supports shared refresh planning;
it grants no capacity and is never stored as a separate cache observation.

A missing collector remains unknown. ZAI/MiniMax collection works without
CodexBar installed. The collectors use provider wire facts independently
checked against CodexBar's MIT-licensed implementations, without copying code.

The private `state/account-usage.json` file is the published observation snapshot.
Read-only limits and native account-pool views use this same snapshot. Interactive
vendor usage caches can change independently; an explicit or scheduled refresh
publishes those readings. Reading never writes or silently clears a refresh error.
Native login identity is still checked before reusing a saved observation.
Failed refreshes preserve the last sample without making its timestamp fresh;
expired windows say `reset_passed`, not zero usage. Balance-only data is kept as
balances/descriptions instead of invented quota percentages. The JSON schema is
`switchback/account-usage@1`. Compound agents may consume it through `sb limits
--json`; this is evidence, not a replacement for the existing account admission
projection or permission to switch an active session. Automatic periodic refresh
is separate from this on-demand command.

Claude Code subscription auth stays native. `sb claude --account NAME` launches the
real `claude` binary with a profile-specific `CLAUDE_CONFIG_DIR`, preserving the
native login and selected capture mode.

A bare interactive launch offers an account picker when at least two profiles
have saved identities. Both the installed `claude` executable and shell function
resolve through `sb claude --mode remote`. The menu shows each slot, its saved
email, and cached usage with stale/unknown labels;
the configured default appears first. Use arrow keys and Enter, or the numbered
menu when fzf is unavailable. Canceling exits without launching Claude.
Duplicate native homes with the same saved account and organization appear
once, preferring the configured default or a named slot. Different organizations
remain separate; matching email addresses alone never collapse accounts.

`--account NAME` skips the picker, including `--account default`. Vendor arguments
such as `--print`, `--resume`, `auth status`, and `--version`, redirected launches,
provider lanes, and a configured default launch profile keep their existing
behavior. Set `SB_CLAUDE_ACCOUNT_PICKER=0` to skip the menu for bare launches too.
Selection applies only to the new process; it does not change defaults, credentials,
running sessions, or conversation history. Saved emails are labels, not live
authentication or quota checks. Profiles without a saved email remain available
through explicit `--account NAME` for initial login.

```sh
sb claude init --account personal                 # isolated profile
sb claude init --account work --copy-user-memory  # copy ~/.claude/CLAUDE.md once
sb claude init --account lab --link-user-memory --link-agents
sb claude accounts
sb claude doctor --account personal
sb claude --account personal --print "status"
```

Profile behavior:

| Item | Default Claude account | Named Claude profile |
|---|---|---|
| Config dir | `~/.claude` | `${SWITCHBACK_RUNTIME_ROOT}/config/claude/NAME` |
| Local transcripts | `~/.claude/projects/` | profile `projects/` directory |
| User memory | `~/.claude/CLAUDE.md` | profile-local unless copied/linked |
| User agents | `~/.claude/agents` | profile-local unless linked |
| Project memory | repo `CLAUDE.md` | same native Claude discovery |

This is manual account selection, not automatic account rotation. If a named profile
does not exist, `sb claude --account NAME` refuses and tells you to initialize it.
Use `sb claude doctor --account NAME` to see exactly which config, memory, agents,
history directory, and native binary Claude will use.

For live transcript diagnostics, `sb watch claude` automatically follows the newest
Claude transcript across `~/.claude` and all named profiles. Add `--account NAME` to
scope it to one profile.

Remote mode accepts an optional `SB_CLAUDE_PERMISSION_MODE` launch input and forwards
it to Claude Code. An explicit `--permission-mode` argument takes precedence. This is
an opaque adapter input: Switchback does not read or evaluate harness policy.

## Heartbeat: sb pulse

`sb pulse` is the cron-safe Switchback heartbeat. Its default fast tier is read-only,
makes no external provider calls, and composes engine, tap, Mode D, Headroom,
LaunchAgent, body archive, lane, registry, usage-flow, and config-drift checks. It
replaces manually remembering to run the scattered doctor and stress checks.

Every run atomically writes `.switchback/state/pulse/last.json` and appends to the
1000-line-capped `.switchback/state/pulse/history.jsonl`. Use `--json` for receipt JSON
on stdout and `--strict` to exit non-zero on warnings. `--live` adds synthetic native
large-payload/stream exercises, one tiny free-lane `scout/code` completion, and the
config-only Codex stress check. Pulse never reloads or restarts services and never
prompts for input.

## Observe

```sh
sb status            # relay/taps/accounts/defaults + native fidelity
sb doctor            # readiness, including native tap/auth warnings
sb verify native     # strict relay/tap/fidelity preflight with exit code
sb verify native --exercise large-payload --exercise stream --exercise websocket
sb native status     # raw engine-native readiness report
sb profiles list     # native profile modes and guarantees
sb profiles env NAME # env/header hints for one profile
sb claude doctor --account personal  # exact native Claude profile paths
sb usage             # request + cost totals from the gateway ledger
sb traces            # recent routed requests
sb watch             # live-tail tap traces + captured bodies
sb watch claude      # live-tail newest Claude transcript across all profiles
sb watch claude --account personal  # live-tail newest transcript in one profile
```

## Settings (remembered in `sb.env`)

`sb settings` (or edit `${SWITCHBACK_RUNTIME_ROOT}/config/sb.env`, see `examples/sb.env.example`):
default mode per tool · default Codex account · default Claude account · Codex
model · reasoning effort · gateway model · full-body capture on/off.

`sb settings` is deliberately small: it is for personal defaults and the few toggles
you change while working. The complete engine config still belongs to Switchback's
typed config CLI; `sb config ...` is a shortcut that automatically targets the live
config at `${SWITCHBACK_RUNTIME_ROOT}/config/switchback.yaml`:

```sh
sb config show
sb config get server.taps
sb config set server.cost_aware true
sb config validate
```

Use the rule of thumb: `sb settings` for everyday defaults, `sb config` for all
gateway/server/provider/account settings.

## Images, video and machine power: `sb ai`

`sb ai` sends image and video jobs to a Switchback gateway that manages a GPU
machine. The gateway wakes the machine for the first job and powers it off
after it has been idle; `sb ai` itself never wakes anything, except
`sb ai hold --wake`.

```
sb ai image "a lighthouse at dusk" --model flux --aspect 16:9 -o light.png
sb ai video "waves roll in" --image light.png --seconds 2 -o waves.mp4
sb ai segment photo.png "the cat"   # segment an image; the mask is saved next to it
sb ai bench             # measure the text models: first token, prompt and decode speed
sb ai doctor            # the speed report: speed against the ceiling, swaps, cache, findings
sb ai tune gpu-box/qwen # A/B/A speed experiments; keeps only what measurably wins
sb ai eval box/a box/b --suite example-short-answers  # answer quality on a suite; who beats whom
sb ai eval --list       # the suites found, with version and case count
sb ai status            # one line per lane, and whether the machine is on; never wakes it
sb ai models            # text, image, video and segment models the gateway offers
sb ai hold 2h "batch"   # keep the machine on for direct work (--wake turns it on now)
sb ai on 1h "batch"     # keep the machine on and wake it (1h by default)
sb ai off               # power the machine off now
sb ai release           # let it go again (ID or --all when there are several holds)
```

- `image` and `video` print the saved file path on stdout and progress on
  stderr. Without `-o` the file goes to `SWITCHBACK_AI_OUT_DIR`, else to the
  current folder.
- `--model` takes the full id or its last part: `flux` finds `<lane>/flux` or
  `image/flux`. An unknown or ambiguous name lists the choices.
  `SWITCHBACK_AI_IMAGE_MODEL` and `SWITCHBACK_AI_VIDEO_MODEL` set defaults.
- `image --aspect W:H --mp N` are sent as the `aspect_ratio` and `megapixels`
  inputs the gateway's workflow binds; `--size WxH` needs `width` and `height`
  bindings. `video --aspect` becomes a `size` (multiples of 32, 0.4 MP or
  `--mp`). Without `--aspect` or `--size`, `video` reads the first frame's
  width and height (PNG, JPEG, WebP) and sends a `size` of the same shape at
  0.4 MP or `--mp`; when it cannot read them it says so and sends no size
  (a square one at `--mp` if given).
  `--seconds` becomes frames at 24 fps, `--frames` sends an exact count.
- Ctrl-C during a video cancels the job on the gateway.
- `segment` uploads the image, runs the gateway's segmentation workflow (a
  `workflow_execution` job: an image in, a mask out) and saves the mask. The
  text after the image is optional and goes to the workflow's `prompt`
  binding. Ctrl-C cancels the job on the gateway, as for a video.
- `on` is a hold with a wake: the machine comes up and stays on for
  `DURATION` (1h by default) and the answer says how to let it go again.
  A machine that already runs is held without a wake, and `on` says it is up.
- `off` asks the gateway to power the machine off now. It refuses while a
  hold is active (unless `--release-holds` ends it first), while the machine
  has work, or while the machine's guard says somebody else is using it,
  and it prints the gateway's reason. A machine that already sleeps is left
  alone, and `off` says it is already off. `sb ai` needs an operator key for it.
- `bench` measures text models through the gateway's OpenAI-compatible API and
  reports the time to the first token, the prompt and the decode speed (tokens
  per second), the total time and the token counts. The first run of each model
  and workload stands alone as cold (it may carry the model load); the median
  of the later runs is the warm number. `--workload` picks `chat` (a 1000 token
  prompt, 256 tokens back) or `read` (a 9000 token document, 16 tokens back);
  `--runs` counts the runs (3 by default). It never wakes the machine by
  itself: without `--wake` it says the machine is off and stops (exit 3). With
  `--wake` it holds the machine for 30 minutes and lets it go again at the end,
  also when a run fails or you press Ctrl-C. `--json` prints the numbers as
  JSON, `-o FILE` writes them there too.
- `status` shows a held machine's lanes as "held: will not power off", with
  each hold's reason, owner, end time (local clock) and minutes left. It shows
  a power-off countdown only when the gateway gives one; `--json` prints the
  gateway's report unchanged.
- `hold` and `release` use the gateway's holds API on the machine named in the
  capacity report (`--host` when it manages several). An older gateway answers
  "this gateway has no holds yet".

Config: `SWITCHBACK_AI_URL` and `SWITCHBACK_AI_KEY` in the environment, else
`KEY=VALUE` lines in `${XDG_CONFIG_HOME:-~/.config}/switchback/ai.env` (the
environment wins). There is no default address. The key goes only into the
`Authorization` header: never on a command line and never in output. Requests
skip any HTTP proxy set in the environment. Exit codes: 0 ok, 1 the gateway
reported an error, 2 usage error, 3 gateway unreachable (or the machine is off,
when `bench` cannot run).

## Files

```
cli/
  sb                       the CLI (zsh, fzf-driven menu + subcommands)
  wrappers/                the per-mode launchers sb execs
    codex-switchback-tap       Mode B tap     (requires_openai_auth so OAuth refreshes)
    codex-switchback-traced    Mode C relay
    codex-switchback-scout     free scout
    claude-switchback-scout    free scout
  examples/                opencode.json · pi-models.json · sb.env.example
  install.sh               symlink into ~/.local/bin
```

Claude named profiles live inside the owned runtime at `${SWITCHBACK_RUNTIME_ROOT}/config/claude/NAME`.

Requires `zsh` and (for the menu) [`fzf`](https://github.com/junegunn/fzf); without
fzf the menu falls back to a numbered prompt.

## Current shortcuts

The live default is observed tap for both subscription CLIs: `codex` and `claude` go through Switchback taps and Headroom. Only `codex-native` and `claude-native` bypass that path.

Provider shortcuts:

```sh
sb codex-zai [args]        # Codex -> Switchback engine relay -> z.ai OpenAI-compatible route
sb claude-zai [args]       # Claude Code -> verbatim Anthropic tap -> Headroom route-only -> z.ai
sb codex-zai-direct [args] # Codex -> Switchback engine relay -> z.ai, no Headroom
sb claude-zai-direct [args] # Claude Code -> z.ai direct API, no Headroom/Switchback capture
sb codex-lmstudio [args]   # Codex -> Switchback gateway -> local/mac-code
sb claude-lmstudio [args]  # Claude Code -> Switchback gateway -> local/mac-code
sb opencode-lmstudio [args] # OpenCode direct LM Studio provider
sb codex-opencode-go [args] # Codex -> Switchback gateway -> OpenCode Go
sb claude-opencode-go [args] # Claude Code -> Switchback gateway -> OpenCode Go
sb opencode-go [args]       # OpenCode direct OpenCode Go provider

sb run codex --with zai [args]
sb run codex --with zai-direct [args]
sb run codex --with opencode-go [args]
sb run claude --with zai-direct [args]
sb run claude --with opencode-go [args]
sb run claude --with lmstudio [args]
sb run codex --with LANE [args]
```

Tap means the native client wire request is forwarded unchanged while observed. Relay/gateway means Switchback receives the client request, normalizes or translates it, chooses the configured route, and then calls the provider.

### Native client capture entrypoints

The command sb capture clients install --plan FILE enrolls installed native
clients through dedicated forward listeners. The plan names each existing public
entrypoint, listener port, readable CA and combined trust bundle. Accounts,
provider choices and model settings stay in the native client. A vendor
executable is pinned before wrapper cutover, with its original bytes and
symlink target retained. The status command reports wrapper, vendor and trust
readiness; repair restores vendor updates or replaced public wrappers through
the same owner. Unavailable capture refuses a new launch.
SB_NATIVE_DIRECT=1 is the explicit process-local uncaptured escape.

A dedicated forward listener can set capture_harness to attach native execution
identity without relying on custom-header support. capture_http_upstreams
enrolls exact HTTP origins, including local model bridges; HTTPS enrollment uses
intercept_hosts. Capture identity and proxy credentials never reach providers.
Changing models at an enrolled endpoint keeps the request's actual model identity.
A ready listener is not body proof: verify indexed request/response body hashes
and native execution identity after a real client launch.

Native SDKs that bypass proxies for local HTTP use a dedicated body tap. Its
`headers.x-switchback-harness` binds the captured identity for both HTTP and
WebSocket calls and remains local to the listener. Provider credentials and
request bodies pass through unchanged.

Local SDK routes may enroll `capture_tap_origins` with `capture_config`. The owner verifies each exact loopback origin is a body tap bound to that harness before granting a port-specific proxy exception. Launch checks the pinned capture configuration; native accounts and remote-provider traffic retain their original settings and proxy capture.

Tap body archives retain native execution identity with each request and response. Native Claude may consume an owned `native-claude-capture.json` route to an independently custodied recorder; listener identity and the pinned configuration are checked before launch, and the prior service can keep existing sessions.

WebSocket frame archives also retain bounded observed model names and reasoning effort. A chunk that contains several model calls keeps every observed model in its metadata while preserving all original frame bytes.

Native capture owners can be updated independently with
`SB_INSTALL_CAPTURE_OWNERS_ONLY=1 ./cli/install.sh`. This preserves running
recorders, their binaries, and the separately enrolled native Claude installer.
`sb capture clients install --plan PLAN` enrolls native clients without changing
their provider or account settings. `sb capture repair status` checks the enrolled
wrappers and generated profiles. A scheduled `capture-repair.py scheduled` cycle
skips current artifacts and routes actual repairs through Compound work, policy,
execution, and receipts. Unavailable listeners defer repair and preserve active
sessions.

To restore the native Claude installer after byte drift, set
`SB_CAPTURE_NATIVE_OWNER_RESTORE_FROM` to its original source file during the
owner-only install. Its bytes must match the existing repair-policy digest.
Rollback preserves the registration and backs up the replaced bytes.

SB_LAUNCH_PROFILE_CONFIG can name the owner-generated audit configuration when
capture listeners live in another recorder generation. Primary gateway
configuration and provider choices remain the source inputs. The repair
authority pins both configurations and refuses drift.

A mounted capture volume is only one archive readiness check. The configured
archive must exist or have an available directory parent; otherwise capture
stays in the local spool and preserves its custody evidence.

The repair owner may enroll one generation from the existing capture backup
registry for native drain-only maintenance. It moves sealed spool segments to
the available archive through governed work and keeps retention deletion
disabled. Active segments and unavailable archives defer safely.

Forward proxy CONNECT failures return `502 Bad Gateway` with a closed client
connection. DNS and TCP establishment share a ten-second deadline. A passthrough
CONNECT tunnel closes after 45 minutes without data in either direction. This
allows 15 minutes beyond the 30-minute minimum that Firebase Cloud Messaging
recommends for push connections. A half-closed tunnel can still carry a reply.
Operational connection
warnings have one thirty-second budget per listener, even when hosts or client
ports change. Each emitted warning carries the cumulative failure count and the
number suppressed since the previous warning. This budget affects diagnostic
output only; capture events, custody counters and routing remain independent.

An enrolled capture generation has a narrow engine upgrade owner:

```sh
sb capture engine-upgrade --generation capture-example --binary /path/to/switchback --source-commit FULL_SHA
```

The default prints an exact plan. `--apply --work WORK --actor ACTOR
--expected-policy POLICY` requires that running work reservation, matching
binary/manifest/enrollment fingerprints, and five seconds without connected
clients. The check ignores sockets in LISTEN, CLOSED and FIN_WAIT_2. All other
reported TCP states defer the operation. The owner retains rollback files,
updates the generation's engine, manifest, backup enrollment and repair authority
together, and restores the prior generation if the new process fails to start.
State and archive locations stay bound to their existing generation. Install this
owner through `SB_INSTALL_CAPTURE_OWNERS_ONLY=1 cli/install.sh`.

The upgrade plan records the input as `binary_sha256` and the staged result
as `installed_sha256`. Both must match again before the service stops.
The receipt records the installed hash as `binary_sha256` and the input as
`source_binary_sha256`. Automatic rollback restores the original bytes.

When the operator explicitly approves a brief interruption, add
`--allow-active-restart --restart-reason "Operator approved maintenance"` to the
plan and apply commands. This mode may disconnect active clients and pause capture
while the service restarts. It still requires the exact running work reservation,
stable service identity, matching owner fingerprints and the same rollback path.
The journal records the reason; the receipt records the mode and connection count
at cutover. Without this explicit option, the five-second quiet gate still applies.


## Choosing a Claude login

~~~sh
claude                                # choose from saved profiles in an interactive terminal
claude --choose-account               # explicitly open the native account picker
claude --choose-account --continue    # choose, then continue that profile's last conversation
claude --account team-a               # launch a particular saved profile
claude --account team-b --resume ID   # resume a chat by id, whichever profile started it
sb claude chats on                    # optional: every launch brings the folder's recent chats along
sb claude memory on --dry-run         # what sharing one memory per project would merge
sb claude accounts --json             # observed native identities and saved pool bindings
sb account inspect --provider claude --slot team-a --json
~~~

The picker and launch banner show the email and organization currently recorded by
Claude. The literal `default` profile is Claude's original native home; the
preferred account is a separate setting. Profiles sharing the same account remain
visible and are labeled as the same login, since their credentials and histories
live in separate homes. Explicit account selection takes precedence over the
configured launch profile. Native account launches clear inherited credential and
profile-home overrides through the existing native environment boundary before
applying the selected home and capture mode.

Each profile keeps its own chat history, so `/resume` and `--continue` list only the
chats of the profile you launched. `--resume ID` copies that one chat into the launched
profile first. `sb claude chats on` (off by default; `sb claude chats` shows it, and it
is in `sb` Settings) makes every launch at a terminal do the same for the current
folder's chats of the last 7 days (`--days N`). The rules are the same in both cases:

- The copy that holds the last thing said wins. File times do not decide, because
  Claude Code rewrites a chat's last lines whenever the chat is opened.
- A copy in which something else was said is never replaced.
- A chat open in a running Claude Code, under any profile, is left alone.
- Nothing is deleted. Lines dropped from a copy that was only opened are kept beside it
  as `<ID>.jsonl.dropped-<time>`.

The copies stay on this machine. A chat reaches the launched account's provider only
when you open it there, and Claude Code may then ask before it continues a chat that
another account started.

Claude's built-in `/login` replaces the login in the active profile. On the next
account listing, selection, status or usage read, Switchback reads that profile's
current native identity. If it differs from the saved pool binding, the report
marks `identity_state: changed` and retains both observed and bound identities.
It never silently rebinds the pool or attributes the new login's usage to the old
account. Restore the intended login before using that profile in an automated
pool. Local identity metadata does not prove live authentication or quota.

The picker selects the account before starting Claude. It does not replace
Claude's built-in `/login` or transfer a running conversation to another profile.

A closed conversation can move. Each profile keeps its own history, so before a
`--resume ID` launch Switchback copies that chat (with its subagent chats, saved
tool output and file checkpoints) into the launched profile from whichever profile
holds its newest copy. The other profiles keep theirs; nothing is deleted. An older
copy in the launched profile is replaced only when the newer one is the same chat
carried further; a copy that went its own way is kept. A chat still open in a
running Claude Code is not copied. A chat that cannot be copied never blocks the
launch. `--continue`, the resume picker and `/resume` inside Claude still see only
the launched profile's own chats.

### One setup for every account

The default profile (`~/.claude` and the user-scope `mcpServers` in
`~/.claude.json`) is the one source of setup. Before every launch of a saved
account, Switchback copies it into that account's home: `settings.json`,
`keybindings.json` and `.lsp.json` as whole files, one link per default skill,
agent, command and output style, the `mcpServers` value, and a link to the
default `.env` when the account has nothing at that path. Logins, history and
every other value stay with the account. `sb claude --account`, `claude
--account` and account pool runs (`sb account run --pool`) do this themselves;
a pool run does it before it checks the settings digest, except a `--profile`
run, whose settings belong to the profile. A launcher that starts
an account home on its own runs the same step first:

~~~sh
sb claude mirror --account seat1   # copy the default setup into one saved account
sb claude mirror --all --json      # every saved account; one report each
~~~

`SB_CLAUDE_MIRROR_DEFAULT=0` turns the step off on every path.

### One memory for every account

Claude Code's automatic memory lives in each profile's home, at
`projects/<project>/memory/` (a `MEMORY.md` index and one file per note), so a
note saved under one account is unknown to the others. `sb claude memory on`
(off by default) gives every project one memory that all saved accounts read
and write:

~~~sh
sb claude memory on --dry-run      # counts, collisions and index sizes; changes nothing
sb claude memory on                # merge and link every project, and link new ones at launch
sb claude memory sync              # repeat the pass (--project PATH, --account NAME narrow it)
sb claude memory                   # on or off, and each account's linked and own folders
sb claude memory off               # stop linking; print the steps that undo the links
~~~

Each project gets one real folder, `<runtime>/shared/claude-memory/<project>/`,
and each saved account's `projects/<project>/memory` becomes a link to it. Claude
Code reads and writes through the link, however it was started. A pass:

- merges every account's notes into the shared folder. The same file name with the
  same bytes is one file. When the bytes differ, the newest copy keeps the name and
  every other version is kept under `_other-versions/<account>/`, which the index
  does not list. The summary names each such file.
- builds one `MEMORY.md`: the newest index first, then each other index's new
  lines, one line per linked note and no line twice. An index that loses a line
  to that rule is kept whole under `_other-versions/<account>/`.
- leaves each account's own folder beside the link as `memory.backup-<time>`. An
  empty folder is just replaced. Nothing is deleted.
- links accounts that have no folder for the project, so they see the notes too.

A project's memory belongs to its git repository, as in Claude Code: every
worktree and subfolder of a checkout shares the main checkout's memory. Only
profiles that record a Claude login take part; a profile that runs another
provider through Claude Code keeps its own memory. A second pass with nothing new
changes nothing. Claude Code loads only the first 200 lines or 25KB of
`MEMORY.md`, so the summary reports the largest merged index and any past that
limit.

`off` leaves the links and notes in place. The steps it prints remove each link
and rename the account's backup back; notes saved while shared stay in the
shared folder.

## Native launch slots

`sb account` manages isolated launch slots; a slot is not an authoritative
provider-account identity. Setup never logs in automatically. For example:

```sh
sb account setup --provider claude --slot seat1 --settings-from /path/to/approved-settings.json \
  --instructions-from /path/to/CLAUDE.md
sb account login --provider claude --slot seat1
sb account status --provider claude --slot seat1 --refresh --json
sb account status --provider claude --slot seat1 --quota-refresh --json
sb account list --provider claude --json
sb account setup --provider codex --slot work
sb account login --provider codex --slot work --device-auth
sb account status --provider codex --slot work --refresh --json
```

`--settings-from` copies only an owned, bounded settings file into an absent
Claude slot and refuses provider or credential overrides. It reports the exact
SHA-256. Existing settings are preserved and must match the requested bytes.
`--instructions-from` similarly seeds a byte-exact CLAUDE.md without replacing
existing instructions; the reported digest covers only that file, not linked
hooks or their executables. Native CLIs own login and credentials. Explicit login runs in the foreground;
`--timeout` sets its deadline (default five minutes). Status without `--refresh` reports
authentication as unknown; login status does not prove quota. Explicit Claude
quota refresh asks the native CLI for `/usage`; a stale or invalid cache is
unknown. Codex refresh uses its native app-server account and rate-limit reads.
It binds a vendor account ID where available, otherwise a hash of the verified
email. The email fallback cannot distinguish two workspaces with the same email;
such slots are conservatively rejected as duplicates.

For a headless Claude task, enroll and authenticate each seat, then explicitly
supply its ordered pool. Native flags after `--` are deliberately limited to
`--print`, `--session-id`, `--permission-mode`,
`--dangerously-skip-permissions`, `--model`, `--max-budget-usd` and one
prompt. Exactly one permission posture is required.

```sh
sb account run --provider claude --pool seat1,seat2 --timeout 600 \
  -- --print --permission-mode plan --session-id UUID "task"
```

Only typed authentication or quota rejection can trigger another seat. The
previous child group must be stopped and the exact session transcript proven
before continuation. If a task has an explicit budget, automatic continuation
is blocked because remaining spend cannot yet be proved. An unavailable pool
returns exit 75 and the earliest known reset. On a later run, a cooldown with
no future reset is checked again through the native auth and quota controls.
It clears only when the original bound identity is confirmed and a fresh quota
reading says the account is available. Unknown or revoked status stays blocked
and is checked again on a later run; this never opens a login browser. Timeout
returns 124. Attempt receipts contain slot, session, timestamps, disposition, and optional settings
digest; they do not contain prompts or tokens.

A caller can bind each launch to `--expected-settings-sha256 HASH` and can
supply `--admission-check-command '["/absolute/checker","arg"]'`. The
callback runs without a shell before each attempt, must return exit zero and
JSON `{"allow":true}`, and is bounded to ten seconds. This checks only the
settings bytes and callback result: it does not attest referenced hook files
or replace the caller's permission and policy authority. Do not use this
interface for governed mutation until that caller verifies those authorities.

`sb account providers --json` combines existing provider presets and
configured provider inventory. For API-key providers, `sb account setup
--provider ID --preset PRESET --api-key-env ENV_NAME` delegates to the
existing provider configuration command; `--base-url` and `--model` are
optional. Native login, native quota and native pool execution for such
providers are unsupported. Their gateway account rotation stays with the
existing gateway configuration.

Codex pools use the permission-preserving capture wrapper and the native
app-server. Supply an explicit approval policy and sandbox:

```sh
sb account run --provider codex --pool work1,work2 --timeout 600 \
  --approval-policy never --sandbox read-only --prompt "task"
```

Only typed account or quota failures can rotate. Continuation uses Codex's
experimental rollout-path API after checking the original thread ID, working
directory, and owned transcript. The API may be unavailable in other Codex
versions; that stops continuation. Approval requests needing interaction stop
the unattended run. Real vendor login, capture, and model execution require
separate live verification.

An existing owned runtime can update only this entrypoint and its helpers with
`SB_INSTALL_ACCOUNTS_ONLY=1 SWITCHBACK_RUNTIME_ROOT=/absolute/runtime PREFIX=/absolute/bin ./cli/install.sh`.
This backs up replaced files and does not build or restart services.
When capture repair is enrolled, the same transaction publishes the native helper,
native installer, public wrappers, private templates, and their recorded digests.
Unexplained changes stop before publication. If an older installer left only the
Codex private template ahead of its enrollment, supply
`SB_ACCOUNT_UPGRADE_PRIOR_CODEX_SOURCE=/absolute/known-source/cli/wrappers/codex-switchback-tap`.
Recovery requires those exact owned source bytes to match the installed template
and the public wrapper to still match the prior pin. Every source, target, and
policy is checked again before writing; later edits invalidate the plan.
Profile repair uses the separately installed Rust CLI, pinned to its install
provenance, so a running older recorder does not need to interpret newer account
configuration. Body draining continues to use the enrolled recorder generation.


### Account profiles, resumable login and capture evidence

Native accounts now live in the existing launch-profile authority as nonsecret
references. Vendor CLIs still own their OAuth tokens, keychains and refresh.
Declared plan labels describe setup; they do not assert live entitlement.
Claude identity includes both account and organization.

Enroll an existing personal login without copying or replacing credentials:

~~~sh
sb account setup --provider claude --slot personal --existing-default --label Personal --plan max-20x
sb account status --provider claude --slot personal --refresh --json
sb account setup --provider claude --slot team-a --label "Team A" --plan team-premium
sb account login --provider claude --slot team-a --background --json
sb account login-status --flow LOGIN_FLOW_ID --json
sb account login-cancel --flow LOGIN_FLOW_ID --json
~~~

Repeat managed setup/login for each account. Background flows expire and can be
cancelled; private authorization URLs appear only while waiting. Keep Codex
device-code login in the foreground with --device-auth; browser login supports
background handoff. Native CLIs refresh usable credentials. Revoked credentials
or interactive consent surface as a login need; unattended execution cannot
complete those human steps.

Inspect and update configuration through its owner:

~~~sh
sb profile accounts list --json
sb profile accounts show team-a --json
sb profile pools list --json
sb profile pools plan team --spec-json '{"provider":"claude","members":["team-a","team-b"],"selection":"ordered","continuation":"shared_transcript","unknown_quota":"allow_attempt"}' --json
sb profile pools apply team --spec-json '{"provider":"claude","members":["team-a","team-b"],"selection":"ordered","continuation":"shared_transcript","unknown_quota":"allow_attempt"}' --expected-revision AUTHORITY_REVISION
~~~

Writes require the current authority revision from list/show. Pools list every
account explicitly; there is no implicit personal-account fallback.
Continuation same_account retains an interrupted session on its originating
account. shared_transcript explicitly permits resuming the exact verified
transcript with another member. It never copies all histories or restarts the
original prompt after an uncertain tool failure. Unknown quota can allow an
attempt or refuse admission.

A native launch profile uses native_target: {"pool":"team"} instead of
provider_lane. Its harness preset keeps settings and permissions pinned; its
native capture policy requires segmented_full_wire; off and metadata-only are not supported by this native runner. The definitions enroll/update
commands accept --spec-json and --expected-revision, plus optional --preset-json
and --capture-json for the referenced entries. Profile apply materializes the
wrapper and conformance record.

Both people and agents use sb account run --profile NAME with an explicit
permission posture and prompt. Codex requires --approval-policy and --sandbox.
Consumers can assert `--expected-pool-name POOL` alongside a profile. The separate
`--pool-name` option selects a pool and cannot be combined with `--profile`.
Other API providers use the existing provider registry, vault and gateway
adapters; native OAuth is offered only where its native adapter supports it.

Shared Claude settings are inline allowlisted rules in native_shared_settings,
referenced by a native profile. The existing materializer owns the three-way
merge and recovery journal:

~~~sh
sb profile settings plan PROFILE --account ACCOUNT --json
sb profile settings status PROFILE --account ACCOUNT --json
sb profile settings apply PROFILE --account ACCOUNT --expected-revision PROFILE_REVISION --expected-settings-revision SETTINGS_REVISION
sb profile settings recover PROFILE --account ACCOUNT --json
~~~

Use `profile_revision` from the plan for `--expected-revision`, and
`settings_revision` for `--expected-settings-revision`. Settings revisions use
one `sha256:` prefix followed by 64 lowercase hex digits, or `missing` when no
file exists. Re-plan after an upgrade before applying a saved plan.

Conflicts preserve local edits. Resolve named keys through settings resolve with
--key KEY --prefer source|local and the same revision guards. Default settings
require explicit --allow-existing-default; automatic run preparation never
supplies it. Credentials and session histories are outside shared-settings
ownership. Unowned wrappers are refused before creating artifact directories,
transaction locks or normalizing authority permissions; the same ownership rule
is checked again under the transaction lock before publication.
Interrupted publication restores only bytes and modes still matching
its journal; later edits remain intact.

Every attempt receipt separates provider outcome from body capture.
Native and provider `sb profile apply` responses both include `doctor.ok` with
post-apply conformance. Capture repair verifies this before archiving sealed
body segments; native account profiles participate in the same repair cycle.
Capture-required runs probe the selected recorder, bind its storage root,
send bounded correlation fields stripped before upstream, and verify exact
observed inference requests. The verifier exports metadata and hashes, not text:

~~~sh
sb body verify-attempt --state-dir STATE_ROOT --attempt ATTEMPT_ID --wait 5 --require-complete --json
~~~

A successful native task with unverified required capture exits 74 and is never
replayed by the pool. Readable, locally sealed and backed-up bodies are distinct
durability claims. Read the terminal native receipt and verifier together:
the recorder alone cannot prove task completion or absence of unseen requests.
Native account Codex uses HTTP Responses for verification; ordinary interactive
Codex retains its existing transport.

Claude continuation forks the exact preceding transcript with an explicit new
native session ID. Receipts retain the logical run's `session_id`, the attempt's
`account_session_id`, and `resumed_from_session_id`. If an attempt does not persist
its new transcript, the pool stops instead of reusing older progress.

Some native clients stop reading at the final SSE event. The Rust tap recognizes
complete protocol frames using the shared SSE parser, then drains the upstream
for at most two seconds and 64 KiB after client disconnect, with at most eight
concurrent drains. Only actual upstream EOF proves complete transport. Timeout,
stream errors, exhausted drain capacity, and ordinary cancellation retain
incomplete capture. A completion marker inside model text does not permit a drain.

Compound admission can pin profile/authority revisions, the native Codex
executable and SHA-256, and settings digests for every selected account.
These checks run again before native spawn. Materialized configuration alone
does not prove authentication, inference, capture or backup.

This design draws on CC Switch's native isolation, composite identities,
login lifecycle, three-way settings merge and journal recovery. It keeps
credentials in their original stores and does not adopt global credential swaps
or shared personal/Team history symlinks.

Inspect a whole pool with the Rust CLI:

~~~sh
sb limits --provider claude --refresh
sb profile pools capacity claude-accounts --json
~~~

The read-only `switchback/native-pool-capacity@1` report distinguishes `available`,
`exhausted`, `needs_login`, `disabled`, and `unknown` members. It binds saved usage
to enrollment, the slot identity, and native login metadata. Old readings,
passed reset times, changed logins, failed refreshes, and incomplete windows do
not imply capacity. Rate-limit and authentication failures take precedence over
earlier positive readings. `--freshness-seconds` defaults to 900 and accepts
1–3600. No refresh or login occurs on this command; use `sb limits --refresh` to
renew observations. The report covers general account limits, includes individual
windows, and grants no Compound admission or permission change.

Status checks preserve an authentication failure until a fresh, complete,
identity-bound native refresh proves recovery. Saved login metadata alone cannot
clear it. Claude login automatically runs that same recovery check and publishes
the updated usage snapshot for account pools. This applies to foreground and
background login. A retained authentication rejection makes login exit nonzero,
so a background flow cannot report completed recovery while the slot still needs
login. Stale, incomplete, failed, or mismatched usage never clears the rejection;
a verified account that is out of quota remains rate-limited. When native refresh
cannot recover an account, `sb limits` reports `relogin_required` and the native
login command remains the recovery path.

See [feature coverage](../FEATURE-PARITY.md) for the broader reference-project
comparison and explicit remaining gaps.

### Efficient usage refresh

`sb limits --refresh-if-due --json` refreshes only collectors that are due.
The Rust policy uses 2-minute intervals near a limit, 5 minutes above 70%,
and 15 minutes otherwise. Failed checks back off to at most 30 minutes.
A reset can bring the next check forward, subject to the minimum retry interval;
it never creates a new quota reading. Disabled accounts and accounts marked as
needing login are skipped by this automatic timing mode.

All `sb limits` refresh batches share an owned, nonblocking lock. An overlapping
caller returns saved readings with `refresh.state=in_progress`; it does not
start another probe. `--refresh` remains an explicit forced check after the
current batch completes. Cancellation leaves a retry checkpoint, preserves sample
timestamps, and releases the lock. Each completed collector publishes its reading
before the next starts, so cancellation or a slow later provider retains partial
progress and its completed retry state. Changes to the observed account identity or
native Codex login revision invalidate old timing.

Agents can inspect the pure Rust decision with
`sb profile accounts refresh-plan --observations-json '[{"key":"example/one"}]' --json`.
This accepts bounded non-secret observations and returns timing only.
The command does not install a background service. Provider collectors still own
their credentials and usage sources; admission and away-mode policy remain separate.

Run the collector integration tests against a real engine:

```sh
cargo test -p sb-server --lib refresh_policy
cargo build -p sb-server --bin switchback
SB_TEST_ENGINE="$PWD/target/debug/switchback" python3 -B cli/tests/sb_usage_refresh.py
```

### Token cost estimates

Saved Claude and Codex accounts are subscriptions, so their logs carry tokens,
not money. `sb costs` estimates what those tokens would cost at the public API
list price. It is off by default and reads nothing until turned on.

```sh
sb costs on          # remember the switch in sb.env
sb costs --json      # read new log bytes, print totals per provider and account
sb costs             # the same as text
sb costs status      # on or off; sb costs off stops it
```

With the switch on, `sb limits --json` adds an optional `cost` object to each
native Claude and Codex account row, in the shape Switchback Bar draws:

```json
"cost": {"currency_code": "USD", "basis": "estimated_from_local_logs",
         "sampled_at": "2026-11-17T19:40:00Z",
         "today": {"amount": 6.42, "tokens": 2632200},
         "last_7_days": {"amount": 71.95, "tokens": 28420250}}
```

`today` is the machine's local calendar day; `last_7_days` is today and the six
days before it. `sb costs --json` also lists those seven days one by one under
`days` for each provider, oldest first. `unpriced_tokens` appears when a model has no pinned price; such
tokens are counted, listed under `unpriced_models` in `sb costs --json`, and
never priced as zero.

`sb limits` never reads a transcript. It shows the totals stored by the last
pass that reached the end, with that pass's `sampled_at`, only while that pass
is at most 15 minutes old and from today's local date; otherwise the rows carry
no `cost` and there is no `cost_summary`. When the stored totals are older than
240 seconds, or there are none, `sb limits` starts one background pass and
returns at once. The read and that start sit under a 2-second guard; on timeout
or error the rows carry no `cost`, and `sb costs --json` shows why under
`limits_step` (with `background_start`: when the last start was, and how many).

The background pass is started at most once per 240 seconds on the machine,
whether or not it succeeds: the caller that holds a non-blocking lock on
`state/usage-cost-start.lock` reads the stamp `state/usage-cost-start.json`
and, when the last start is older than 240 seconds, replaces the stamp
(written to a temporary file, then renamed) before it starts the pass. Callers
that arrive together find the lock held and start nothing; no caller waits.
The pass runs without a shell, in its own session, with its standard streams on
/dev/null and no other inherited files, at nice 10. It takes the pass lock
without waiting and exits at once when another pass holds it. It stops reading
after 110 seconds and is killed at 120; what it read is kept, the next pass
continues from there, and the stored totals of the last complete pass stay as
they were until a pass reaches the end. `sb costs` runs its pass in the
foreground.

A row's `cost` leaves out a window with no tokens (an idle account shows no
cost rather than $0.00); `cost_summary` keeps zeros. It also holds only the
windows whose split by account is known. While
more than 2% of a provider's tokens in a window are unattributed, every
account's figure for that window is known to be low, so that window is left out
of the rows (both left out means no `cost` on the row). The provider totals do
not depend on the split; `sb limits --json` gives them as a top-level
`cost_summary`, one entry per provider with `today`, `last_7_days` and the
`unattributed` part of each.

Sources and reading. Claude transcripts come from the default Claude home and
every saved Claude account home (every `*.jsonl` under `projects/`, nested
subagent folders included); symlinked folders are not followed. Codex logs come from
each Codex account home (`sessions/` and `archived_sessions/`); a
`token_usage_record` line counts once by its response id, and older logs fall
back to `token_count` events. State lives in `state/usage-cost.sqlite` (an
absolute `SB_USAGE_COSTS_STATE` moves it, for a dry run): per file
the offset after the last complete line and a hash of the bytes before it, so a
pass reads only new bytes, and a rewritten or shrunk file is read again without
counting a message twice. The first pass skips files untouched for eight days
(`coverage_since`); messages older than eight days leave the state.

Copies and accounts. "Chats follow you" copies a chat into each account's home,
so one message can sit in several homes. Each message counts once (message id
plus request id). A copy that begins with the bytes of a chat already read is
not read again. A message is charged to the account whose home the collector
first saw it in; a home is charged to the login it records. Another account's
home that shows the message counts as a later copy only if the collector had
read that home to its end, without the message, in the same pass or after.
Otherwise, which includes the first pass for chats that already sit in several
homes, the message goes to an explicit `unattributed` row in `sb costs --json`
instead of a guess. That share leaves the 7-day window after a week of regular
runs. Every pass checks every file.

The homes, and the account each is charged to, come from the saved slots and the
logins the homes record. `CLAUDE_CONFIG_DIR` and `CODEX_HOME`, which point a
shell at one account, are not read, and the background pass gets a fixed short
environment, so a shell and the menu bar count the same homes for the same
accounts.

Prices are pinned in `cli/native_account_prices.py` with the pages and the date
they were read. Fast mode and US-only inference multipliers, Haiku 5.5's
100K-token tier and OpenAI's 272K-token long-context rule are applied per
request.

### Native macOS menu bar

Switchback Bar reads the same published account observations as `sb limits`
and Compound. It lists every account separately, with usage windows, remaining
quota, reset countdowns, balances and dated errors. Pin individual accounts in
the menu bar; stale, incomplete and failed readings display `?`. Tool quotas and
estimated local usage stay separate from generation capacity.

Select an absolute build directory for your machine, then run:

```sh
sb menubar build --scratch-path "$SWITCHBACK_MENUBAR_SCRATCH"
sb menubar install --launch-at-login --scratch-path "$SWITCHBACK_MENUBAR_SCRATCH"
sb menubar start
sb bar open        # open the panel even when macOS hides the menu bar item
sb bar window      # open the Switchback window: what runs, models, machines, accounts
sb menubar status
```

Set `SWITCHBACK_MENUBAR_SCRATCH` to that directory before building.
Installation uses the current Switchback runtime, retains a prior owned app for
rollback and can register the app for the next login. Start runs the accessory app
in the background without opening a window or browser. The app delegates refresh
timing and coalescing to Switchback. Completed collectors publish before later
checks, preserving partial progress. Quit and forced refresh are in the menu.
See [the native client](../apps/menubar/README.md) for tests and headless previews.

For abandoned body segments, run `switchback body recover --confirm --unsealed-only`
with the store's explicit `--state-dir` and `--archive-root`. This maintenance
mode skips existing manifests without reading their bodies, keeps active writer
locks, and seals recovered frames for the normal checksum-verified backup path.
It does not certify skipped historical segments or recover already missing bodies.
The default `body recover --confirm` retains full historical verification.

HTTP admission and capture preparation keep large error responses behind a box;
successful admission and response bodies keep their existing behavior. The lockfile
also includes compatible Quinn, Rustls, WebPKI, and Zstandard security patches.

Bounded recovery also checks store ownership before replay. A shared archive is
only a discovery surface: another store's abandoned segment is left unchanged.

Body status also exposes exact unsealed_segment_count and
oldest_unsealed_last_event_at_unix_ms fields from segment metadata. Active writers
are included. A scheduled consumer can pair these with backup age, capture mode,
queue drops and recent body counts to surface stalled recovery without scanning
historical bodies or creating another watchdog.


The live writer prepares compression and segment rotation before reserving the
SQLite writer. Only append and index publication share that reservation. This
keeps slow segment sealing from blocking unrelated taps while preserving the
rule that a failed index reservation appends no duplicate frame. Every stall
that degrades admission now logs its request, stage, elapsed time and error.
