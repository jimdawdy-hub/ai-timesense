# Changelog

## v0.0.2 — 2026-12-23

### Shorter clock lines

Claude Code, Codex, Hermes and Antigravity now receive the same compact timestamp. The current weekday, date, local time and time zone stay visible on every turn.

```text
[timesense: Tue 2026-12-22 23:09 CST · new session · born 2026-12-19]
[timesense: Tue 2026-12-22 23:12 CST]
[timesense: Wed 2026-12-23 08:20 CST · new day · 9h8m since last message · born 2026-12-19]
```

- Removed time-of-day labels such as `(night)`, the birthday weekday and the calculated age from automatic stamps.
- Kept elapsed time after an hour, across day changes and during long tasks. The clock no longer repeats the previous timestamp.
- Kept the full birthday and age available through `python3 core/timesense.py birthday NAME`. Existing birthdays and session files need no migration.

### Upgrading

This is the first tagged release. Earlier untagged builds reported `0.3.0`, which sorts above `0.0.2`. If your installer skips lower versions, select the `v0.0.2` tag explicitly and rerun the installer for your agent.
