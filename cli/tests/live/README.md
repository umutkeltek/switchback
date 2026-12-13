# Live Codex session-fault scripts

These scripts run the real `codex` binary, the real `codex-switchback-tap` wrapper,
the real `cli/sb` and a real Switchback tap in a throwaway HOME. A fake Responses
API (`codex_fault_lab.py mock`) stands in for chatgpt.com, so no live sign-in,
session or listener is touched. They are not in CI (CI has no codex binary); run
them by hand or from an agent.

| Script | Question | Passes when |
|---|---|---|
| `codex_account_isolation.zsh` | Does starting a session on another account through `sb codex --mode tap` stop a running session? | The long session finishes all its steps, every request it made carried its own sign-in, and its `auth.json` and `~/.codex/auth.json` never change. Three setups: separated sessions (the live setting), the shared pool (the code default, where a second shared account must be refused) and a session started outside `sb` (like a bare `codex` or a T3 chat). |
| `codex_network_recovery.zsh [between\|streaming]` | Does a session stuck by a network cut (Cloudflare WARP switched off) come back? | The session finishes its task and gets its next answer at most 60 s after the network is back. A proxy drops all bytes without closing anything during the cut, then serves new connections again while the old ones stay dead. |

Needs: `codex` on PATH (or `FAULT_LAB_CODEX`), python3 with aiohttp, `nc`, and a
Switchback server binary: `FAULT_LAB_SWITCHBACK_BIN`, else `target/release` or
`target/debug` of this checkout.

Options:

- `FAULT_LAB_SB=<path>` runs another `sb` (for example an old one, to show the
  account script catches the fault fixed in 21ac4b3).
- `FAULT_LAB_HEADROOM_PY=<python of a Headroom install>` adds a private Headroom
  between the tap and the upstream, as in the live chain. Accounts then use
  API-key sign-ins, because Headroom sends ChatGPT sign-ins to chatgpt.com with no
  override.
- `FAULT_LAB_CUT_SECONDS`, `FAULT_LAB_LIMIT_SECONDS`, `FAULT_LAB_GIVE_UP_SECONDS`
  shape the network test; `LAB_KEEP=1` keeps the temporary folder and logs.

```sh
zsh cli/tests/live/codex_account_isolation.zsh
zsh cli/tests/live/codex_network_recovery.zsh
```
