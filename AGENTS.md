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
| Write state only with `with _state_lock(path) as st: state = st.load(); ...; st.save(state)`. | No public save function exists; `test_state_is_written_only_under_the_lock`. |
| Core code must run on Python 3.9, the stock macOS `python3` that hooks call. | CI job `macos-system-python`. |
| Parse timestamps only with `_parse_iso`, compare them as timezone-aware datetimes, and never sort ISO strings. | Behavior tests only (cross-timezone, corrupt state). Nothing stops a new parse site. |
| Antigravity runs hook commands from the plugin directory. | Unverified: the contract table marks it so. Confirm it against Antigravity's docs before relying on it. |

When the operator corrects you, fix the mistake and add its rule here. If the
rule is already here and nothing enforces it, add the enforcement in the same
change. An exception goes on the offending line with a reason, an expiry date
and the approving human's name.
