---
name: ai-timesense
description: Read the [timesense: ...] clock line on each turn to know the current date and time and how long it has been since the last message. Use when resolving "tomorrow", "this morning", "later" or other relative times, or when the user asks how long something took.
---

# ai-timesense

Each user turn starts with a clock line:

- `[timesense: Sat 2026-12-19 21:30 CST (evening) · new session]`
- `[timesense: Sat 2026-12-19 21:56 CST (evening)]`
- `[timesense: Sat 2026-12-19 23:10 CST (night) · 1h14m since your last message (21:56, evening)]`
- `[timesense: Sun 2026-12-20 08:15 CST (morning) · new day · 9h5m since your last message (yesterday Sat 23:10, night)]`

The gap part appears only when an hour or more has passed or the day changed.

1. **Resolve relative times against the turn that said them.** If the user said "let's continue tomorrow" in a turn stamped Saturday and the current line says Sunday, tomorrow is now. Don't ask them to repeat it.
2. **Use the time; don't recite it.** Mention the time or the gap only when it matters, such as after a long break, near a deadline, or when asked.
3. **During long work inside one turn, the line goes stale.** If you need the current time mid-task, run `date`.
