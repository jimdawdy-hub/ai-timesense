# ai-timesense

A lightweight background clock for AI agents — packaged as standalone plugins for **Claude Code**, **Codex CLI**, **Hermes Agent**, and **Antigravity / Gemini**.

Zero third-party dependencies (Python 3.9+ standard library only). One core (`core/timesense.py`), four thin adapters.

## What the agent sees

One line at the start of every turn:

```text
[timesense: Sat 2026-12-19 21:30 CST (evening) · new session]
[timesense: Sat 2026-12-19 21:56 CST (evening)]
[timesense: Sat 2026-12-19 23:10 CST (night) · 1h14m since your last message (21:56, evening)]
[timesense: Sun 2026-12-20 08:15 CST (morning) · new day · 9h5m since your last message (yesterday Sat 23:10, night)]
```

Each turn keeps its own stamp in the conversation history, so when you say "let's pick this up tomorrow" and come back the next morning, the agent sees both moments. The gap note appears only after an hour or more, or when the day has changed, so it also survives context compaction, which can drop the earlier stamps.

A line costs about 15 to 30 tokens. The only stored state is one small file per session holding the time of its last message.

## Repository Layout

```text
ai-timesense/
├── core/
│   ├── timesense.py              # Single source of truth (zero-dep stdlib)
│   └── SKILL.md                  # How the agent should read the clock line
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
    ├── test_timesense.py         # Core, adapter, installer & manifest tests
    └── test_harness_contracts.py # Runs every hook the way its harness does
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
- **Hermes Agent:** Runs in-process via `pre_llm_call`. Hermes plugins under `~/.hermes/plugins/` are opt-in: `install.py` runs `hermes plugins enable ai-timesense` automatically (or add it to `plugins.enabled` in `~/.hermes/config.yaml`), then restart Hermes. Keep `gateway.message_timestamps.enabled: false` in `~/.hermes/config.yaml` to avoid double time stamps.
- **Antigravity / Gemini:** Uses native root `hooks.json` with `SessionStart` and `PreInvocation`. Gated on `invocationNum == 0` so multi-step tool loops only evaluate once per user turn, returning strict camelCase `injectSteps` protojson (`systemMessage` persists in the trajectory and renders as a collapsible System Message row in the UI on non-suppressed turns).

## State

Each session's last-message time is stored in `~/.local/state/ai-timesense/sessions/` (or `$AI_TIMESENSE_STATE_DIR`, or `$XDG_STATE_HOME/ai-timesense`; `$PLUGIN_DATA` is used only if `$HOME` is read-only). Files for sessions idle 30 days are deleted at the next session start. To reset, delete that folder.

## Development

```bash
python3 scripts/sync.py                       # sync core/ -> plugins/
python3 scripts/sync.py --check               # verify zero drift & version parity
python3 -m unittest discover -s tests -v      # run test suite
```

## License

MIT
