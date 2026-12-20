# ai-timesense

A lightweight background clock for AI agents — packaged as standalone plugins for **Claude Code**, **Codex CLI**, **Hermes Agent**, and **Antigravity / Gemini**.

Zero third-party dependencies (Python 3.9+ standard library only). One core (`core/timesense.py`), four thin adapters.

## What the agent sees

One line at the start of every turn:

```text
[timesense: Sat 2026-12-19 21:30 CST (evening) · new session · born today]
[timesense: Sat 2026-12-19 21:56 CST (evening)]
[timesense: Sat 2026-12-19 23:10 CST (night) · 1h14m since your last message (21:56, evening)]
[timesense: Sun 2026-12-20 08:15 CST (morning) · new day · 9h5m since your last message (yesterday Sat 23:10, night) · age 1d (born Sat 2026-12-19)]
```

During long work inside one turn, a fresh line follows a tool call once ten minutes have passed since the last line (Claude Code, Codex and Antigravity):

```text
[timesense: Sun 2026-12-20 08:52 CST (morning) · 37m since your last message (08:15)]
```

Each turn keeps its own stamp in the conversation history, so when you say "let's pick this up tomorrow" and come back the next morning, the agent sees both moments. The gap note appears only after an hour or more, or when the day has changed, so it also survives context compaction, which can drop the earlier stamps.

A line costs about 15 to 30 tokens.

### The agent's age

The first stamp an agent ever gets is its birthday. New sessions and new days show its age, so years from now it still knows how long it has been running. The birthday is when its time sense started, not when its model was trained or released, and it carries across model upgrades.

Each agent name has one birthday per machine: `claude`, `codex`, `hermes` or `antigravity`, unless `AI_TIMESENSE_NAME` gives the agent its own name. Set it when several agents of one kind share a machine, such as two Hermes profiles.

```bash
python3 core/timesense.py birthday claude                        # show it
python3 core/timesense.py birthday claude --set 2026-12-19T21:30  # set or restore it
```

## Settings

| Variable | Effect |
|---|---|
| `AI_TIMESENSE_TZ` | Show times in this zone, such as `America/Chicago`, instead of the machine's. Use it for agents on a server set to UTC. |
| `AI_TIMESENSE_NAME` | The name whose birthday and age this agent uses. Defaults to the harness name. |
| `AI_TIMESENSE_STATE_DIR` | Where state is kept (see below). |

## Repository Layout

```text
ai-timesense/
├── core/
│   ├── timesense.py              # Single source of truth (zero-dep stdlib)
│   └── SKILL.md                  # How the agent should read the clock line
├── .claude-plugin/marketplace.json
├── .agents/plugins/marketplace.json
├── plugins/
│   ├── claude/                   # Claude Code plugin (SessionStart, UserPromptSubmit, PostToolUse)
│   ├── codex/                    # Codex CLI plugin (SessionStart, UserPromptSubmit, PostToolUse)
│   ├── hermes/ai-timesense/      # Hermes in-process plugin (pre_llm_call)
│   └── antigravity/              # Antigravity plugin (PreInvocation; invocationNum 0 is the user's turn)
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

Before its first change to an existing hook settings file, the installer saves a copy beside it as `<file>.bak-ai-timesense` (for example `~/.claude/settings.json.bak-ai-timesense`). Later installs leave that copy alone, so it always holds your settings from before ai-timesense.

### Per-agent notes

- **Claude Code:** Uses plain stdout on `SessionStart` and `UserPromptSubmit` (reliable across CLI and IDE extensions), and `hookSpecificOutput.additionalContext` JSON on `PostToolUse` for mid-task stamps. Can also be added as a marketplace plugin via `.claude-plugin/marketplace.json`.
- **Codex CLI:** Hooks are on by default (a stable feature); only `hooks = false` under `[features]` in `~/.codex/config.toml` turns them off. After installing, run `codex` once and approve the new hook hash in `/hooks`. Marketplace packaging is in `.agents/plugins/marketplace.json` and `plugins/codex/.codex-plugin/plugin.json`.
- **Hermes Agent:** Runs in-process via `pre_llm_call`, once per user turn. It has no mid-task stamps: Hermes's only mid-turn hook (`transform_tool_result`) keeps one plugin's result, so a stamp could displace another plugin's change, such as a security-guidance warning. Hermes plugins under `~/.hermes/plugins/` are opt-in: `install.py` runs `hermes plugins enable ai-timesense` automatically (or add it to `plugins.enabled` in `~/.hermes/config.yaml`), then restart Hermes. Keep `gateway.message_timestamps.enabled: false` in `~/.hermes/config.yaml` to avoid double time stamps.
- **Antigravity / Gemini:** Uses native root `hooks.json` with `PreInvocation` only, run from the plugin folder. `invocationNum` is 0 for the user's turn and counts up for each model call after it (confirmed on Antigravity CLI 1.5.30), so later invocations are mid-task and stamp only after ten minutes of work. `SessionStart` isn't hooked because it fires in the same second as the first `PreInvocation`. Output is strict camelCase `injectSteps` protojson (`systemMessage` persists in the trajectory and renders as a collapsible System Message row in the UI on non-suppressed turns).

## State

State lives in `~/.local/state/ai-timesense/` (or `$AI_TIMESENSE_STATE_DIR`, or `$XDG_STATE_HOME/ai-timesense`; `$PLUGIN_DATA` is used only if `$HOME` is read-only).

- `sessions/` holds one small file per session: the time of its last message and of its last stamp. Files for sessions idle 30 days are deleted whenever a session starts. Deleting the folder resets every session.
- `life/` holds one birthday file per agent name. Nothing ever deletes it, and hooks never rewrite it, even if it becomes unreadable; only `birthday NAME --set` replaces it. Back it up with the rest of your home directory if the agent's age matters to you.

## Development

```bash
python3 scripts/sync.py                       # sync core/ -> plugins/
python3 scripts/sync.py --check               # verify zero drift & version parity
python3 -m unittest discover -s tests -v      # run test suite
```

## License

MIT
