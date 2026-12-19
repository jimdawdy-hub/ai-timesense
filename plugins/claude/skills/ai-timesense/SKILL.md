---
name: ai-timesense
description: Interpret [timesense: ...] background clock tags for chronology, elapsed durations, day/period rollovers, and work cadence. Use when asked about how long a session has been running or when resolving relative time expressions like "tomorrow" or "this morning".
---

# ai-timesense

When `ai-timesense` hooks are active, the harness attaches compact background clock tags in the format:

- `[timesense: Sat 2026-12-19 14:00 CST (afternoon) · new session]`
- `[timesense: +23m · 14:23 CST]`
- `[timesense: 14:30 CST · active 30m since last tag]`
- `[timesense: Sun 2026-12-20 08:12 CST (morning) · NEW DAY (tomorrow from last msg: Sat 23:15 night, +8h57m)]`
- `[timesense: Tue 2026-12-22 09:30 CST (morning) · +2d10h since last msg (Sat Dec 19, night)]`

## How to use them

1. **Silent rapid turns mean continuity (re-anchored every 30m).** When a turn carries no `[timesense: ...]` tag, less than 5 minutes have elapsed since the previous turn in the same day and period, and less than 30 minutes have elapsed since the last emitted tag.
2. **Resolve relative time words against the turn that uttered them.** If an earlier message said "let's continue tomorrow" or "in the morning" and a newer tag says `NEW DAY` or `(morning)`, treat that future moment as *now* without asking the user to repeat it.
3. **Treat duration and cadence as background context, not filler.** Do not robotically announce the timestamp or elapsed minutes in every reply. Mention time only when it matters (e.g., resuming after a long break, checking a deadline, noticing a day rollover, or answering a question about timing).
4. **Query full timing on demand.** If the user asks how long you have been working on a session or wants clock stats, locate `scripts/timesense.py` relative to this `SKILL.md` (`../../scripts/timesense.py`) and run:
   ```bash
   python3 ../../scripts/timesense.py status
   ```
   To clear local timing state:
   ```bash
   python3 ../../scripts/timesense.py reset --all
   ```
