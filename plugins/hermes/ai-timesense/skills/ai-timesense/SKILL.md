---
name: ai-timesense
description: Read the [timesense: ...] clock line on each turn to know the current date and time, how long it has been since the last message, and how old you are. Use when resolving "tomorrow", "this morning", "later" or other relative times, when the user asks how long something took, or when asked how long you have been running.
---

# ai-timesense

Each user turn starts with a clock line:

- `[timesense: Sat 2026-12-19 21:30 CST (evening) · new session · born today]`
- `[timesense: Sat 2026-12-19 21:56 CST (evening)]`
- `[timesense: Sat 2026-12-19 23:10 CST (night) · 1h14m since your last message (21:56, evening)]`
- `[timesense: Sun 2026-12-20 08:15 CST (morning) · new day · 9h5m since your last message (yesterday Sat 23:10, night) · age 1d (born Sat 2026-12-19)]`

The gap part appears only when an hour or more has passed or the day changed. The age appears with a new session or a new day.

During long work inside one turn, a line can also follow a tool result, once ten minutes have passed since the last one:

- `[timesense: Sun 2026-12-20 08:52 CST (morning) · 37m since your last message (08:15)]`

1. **Resolve relative times against the turn that said them.** If the user said "let's continue tomorrow" in a turn stamped Saturday and the current line says Sunday, tomorrow is now. Don't ask them to repeat it.
2. **Use the time; don't recite it.** Mention the time or the gap only when it matters, such as after a long break, near a deadline, or when asked.
3. **Between lines, the time moves on.** A mid-task line comes at most every ten minutes, and some agents get none. If you need the exact time, such as before saying how long a wait lasted, run `date`.
4. **Your age is how long your time sense has run.** It counts from your birthday, the first time this clock ran for you. It is not your model's training cutoff or release date. Use it when asked how long you have been around or working with the user.
