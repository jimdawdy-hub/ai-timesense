# ai-timesense

A lightweight, adaptive background clock for AI agents — packaged as standalone plugins for **Claude Code**, **Codex CLI**, **Hermes Agent**, and **Antigravity / Gemini**.

Zero third-party dependencies (Python 3 stdlib only). One canonical core engine (`core/timesense.py`), four thin native adapters.

## Why not just stamp every prompt with `date`?

A stateless timestamp on every prompt has two problems:

1. **Token waste during active work.** Rapid back-and-forth coding turns don't need a full `Saturday, 2026-12-19 02:03 PM CST (afternoon)` repeated 30 times an hour.
2. **No sense of duration or rhythm.** Raw timestamps don't tell the model whether a gap was 45 seconds, 9 hours overnight, or a return from a multi-day break after an active coding burst.

`ai-timesense` keeps a tiny, lock-protected atomic state file (`~/.local/state/ai-timesense/state.json`) per session and emits **only what changed** — giving the agent:

- **Chronology** — session start anchors, day rollovers (`NEW DAY`), and cross-session history (`2nd session today · last active 3h10m ago`).
- **Duration** — exact elapsed time between turns (`+23m`, `+8h57m`, `+2d11h`) plus a 30-minute re-anchor during sustained rapid bursts so the wall clock never drifts silently.
- **Periodicity / cadence** — lightweight burst/break detection from a 20-sample active-gap ring buffer (`active burst (~1m/turn)`, `resumed from pause (prev cadence ~2m)`).

## Token Budget

| Situation | Persisted harnesses (Claude Code, Codex, Hermes, Antigravity) | Approx tokens |
|---|---|---:|
| Session start | `[timesense: Sat 2026-12-19 14:00 CST (afternoon) · new session]` | ~14 |
| Rapid turn (`< 5m`, same day & period) | *(silent — nothing injected; re-anchored every 30m)* | **0** |
| Sustained rapid burst (30m since last tag) | `[timesense: 14:30 CST · active 30m since last tag]` | ~10 |
| Short pause (`5m–60m`) | `[timesense: +23m · 14:23 CST]` | ~8 |
| Period shift or `>= 60m` gap | `[timesense: Sat 2026-12-19 17:15 CST (evening) · +3h15m since last msg (afternoon)]` | ~18 |
| Overnight rollover | `[timesense: Sun 2026-12-20 08:12 CST (morning) · NEW DAY (tomorrow from last msg: Sat 23:15 night, +8h57m)]` | ~22 |
| Multi-day gap | `[timesense: Tue 2026-12-22 09:30 CST (morning) · +2d11h since last msg (Sat Dec 19, night)]` | ~20 |

For genuinely stateless/ephemeral harnesses where prior turn context is not replayed, pass `--ephemeral` (or set `AI_TIMESENSE_HERMES_EPHEMERAL=1` in Hermes) to emit a compact anchor + session age/cadence on every turn.

## Repository Layout

```text
ai-timesense/
├── core/
│   ├── timesense.py              # Single source of truth (zero-dep stdlib)
│   └── SKILL.md                  # Guidance for interpreting [timesense: ...] tags
├── .claude-plugin/marketplace.json
├── .agents/plugins/marketplace.json
├── plugins/
│   ├── claude/                   # Claude Code plugin (SessionStart + UserPromptSubmit)
│   ├── codex/                    # Codex CLI plugin (SessionStart + UserPromptSubmit)
│   ├── hermes/ai-timesense/      # Hermes in-process plugin (pre_llm_call)
│   └── antigravity/              # Antigravity plugin (SessionStart + PreInvocation gated on invocationNum == 0)
├── scripts/
│   ├── sync.py                   # Copies core/ into standalone plugin bundles (--check for CI + version parity)
│   └── install.py                # Safe atomic hook-merging installer/uninstaller (--dry-run, --agent, --uninstall)
└── tests/
    └── test_timesense.py         # Unit, concurrency, installer, manifest & adapter tests
```

Each plugin folder is **self-contained** (no brittle `../../` paths or symlinks). `scripts/sync.py --check` enforces byte-for-byte parity with `core/` and version parity across plugin manifests.

## Install

### Quick install (local machine, merges safely into existing configs)

```bash
python3 scripts/install.py --dry-run          # preview changes
python3 scripts/install.py --agent all        # claude, codex, hermes, antigravity
python3 scripts/install.py --agent claude     # single agent
python3 scripts/install.py --uninstall        # remove cleanly
```

### Per-agent notes

- **Claude Code:** Uses plain stdout on `SessionStart` and `UserPromptSubmit` (reliable across CLI and IDE extensions). Can also be added as a marketplace plugin via `.claude-plugin/marketplace.json`.
- **Codex CLI:** Requires `[features] hooks = true` in `~/.codex/config.toml`. After installing, run `codex` once and approve the new hook hash in `/hooks`. Marketplace packaging is in `.agents/plugins/marketplace.json` and `plugins/codex/.codex-plugin/plugin.json`.
- **Hermes Agent:** Runs in-process via `pre_llm_call`. Hermes plugins under `~/.hermes/plugins/` are opt-in: `install.py` runs `hermes plugins enable ai-timesense` automatically (or enable it manually in `~/.hermes/config.yaml` under `plugins.enabled`) and restart Hermes. Hermes already persists `pre_llm_call` context across turns in its `api_content` sidecar for standard API modes (set `AI_TIMESENSE_HERMES_EPHEMERAL=1` only for stateless modes like `codex_app_server`). Keep `gateway.message_timestamps.enabled: false` in `~/.hermes/config.yaml` to avoid duplicate timestamps alongside Hermes's built-in date header.
- **Antigravity / Gemini:** Uses native root `hooks.json` with `SessionStart` and `PreInvocation`. Gated on `invocationNum == 0` so multi-step tool loops only evaluate once per user turn, returning strict camelCase `injectSteps` protojson (`systemMessage` persists in the trajectory and renders as a collapsible System Message row in the UI on non-suppressed turns).

## CLI

```bash
python3 core/timesense.py status                    # show active session age, turn count, cadence
python3 core/timesense.py status --agent claude     # filter by agent
python3 core/timesense.py status --json             # machine-readable status
python3 core/timesense.py reset --all               # delete stored state
python3 core/timesense.py version
```

State location defaults to `$AI_TIMESENSE_STATE_DIR`, then `$XDG_STATE_HOME/ai-timesense`, then `~/.local/state/ai-timesense/state.json` (falling back to `$PLUGIN_DATA` / `$CLAUDE_PLUGIN_DATA` only if `$HOME` is unwritable). Sessions older than 90 days are auto-pruned and the file is strictly capped at 200 sessions. Concurrent writes are serialized via an advisory lock file.

## Development

```bash
python3 scripts/sync.py                       # sync core/ -> plugins/
python3 scripts/sync.py --check               # verify zero drift & version parity
python3 -m unittest discover -s tests -v      # run test suite
```

## License

MIT
