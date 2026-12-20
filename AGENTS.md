# AGENTS.md

ai-timesense ships one Python core to four agent harnesses. Most past mistakes
came from treating one harness like another, or from editing a copy instead of
the source.

Check before committing (CI runs the same command):

```sh
python3 scripts/sync.py && python3 -m unittest discover -s tests
```

## Rules and what enforces them

| Rule | Enforced by |
|---|---|
| Each harness's hook facts (environment variables, working directory, event names, payload or kwargs) live once, with a source, in `HARNESSES` and `HERMES_PRE_LLM_CALL_KWARGS` in `tests/test_harness_contracts.py`. Never copy one harness's convention into another's manifest. | `test_every_hook_command_runs_under_its_harness` runs every hook command under its harness's exact environment; the Hermes loader test calls the hook with Hermes's real kwargs. |
| Edit `core/timesense.py` and `core/SKILL.md` only, then run `python3 scripts/sync.py`. The files under `plugins/` are generated copies. | `sync.py --check` inside `test_manifests_and_sync_parity`; a generated header in each Python copy. |
| `VERSION` in `core/timesense.py` is the version source; manifests must match it. | `sync.py --check`. |
| Keep state to one file per session (`_session_file`). A shared state file caused the lost-update bugs (CR-04, WR-06). | Design: no shared state file exists; `test_parallel_sessions_keep_separate_clocks`. |
| A birthday file (`life/`) is written once and never rewritten by a hook, even when unreadable. Only `birthday NAME --set` replaces it. | `_birthday` writes with `_write_json(replace=False)`, an atomic create-if-absent; `test_unreadable_birthday_is_never_overwritten`, `test_birthday_outlives_idle_session_cleanup`. |
| The plugin's `hooks.json` is the one list of hooked events. The quick installer reads it (`manifest_events`); never list events in `install.py`. | Design: `manifest_events`; `test_installer_idempotent_preserves_siblings_and_uninstalls_cleanly` compares installed events with the plugin's. |
| Core code must run on Python 3.9, the stock macOS `python3` that hooks call. | CI job `macos-system-python`. |
| Parse timestamps only with `_parse_iso`, compare them as timezone-aware datetimes, and never sort ISO strings. | Behavior tests only (time zone change, corrupt state). Nothing stops a new parse site. |
| Antigravity runs plugin hook commands from the plugin directory, and `invocationNum` is 0 for the user's turn and counts up per model call after it. | `HARNESSES["antigravity"]` in the contract test (cwd = plugin dir), sourced from Antigravity's plugin docs and a live probe on Antigravity CLI 1.5.30; `test_antigravity_invocation_gating_and_schema`. |

When the operator corrects you, fix the mistake and add its rule here. If the
rule is already here and nothing enforces it, add the enforcement in the same
change. An exception goes on the offending line with a reason, an expiry date
and the approving human's name.
