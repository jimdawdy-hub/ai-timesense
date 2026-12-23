---
name: ai-timesense
description: Use the clock line to interpret relative dates, elapsed time, and how long the agent has used ai-timesense.
---

# ai-timesense

Each turn starts with a local timestamp. A new session or a new day also shows the agent's birthday.

```text
[timesense: Tue 2026-12-22 23:09 CST · new session · born 2026-12-19]
[timesense: Tue 2026-12-22 23:12 CST]
[timesense: Wed 2026-12-23 08:20 CST · new day · 9h8m since last message · born 2026-12-19]
```

- Resolve relative dates from the turn where the user spoke. If they said “tomorrow” on Tuesday, they meant Wednesday.
- After an hour or a date change, the next turn includes the elapsed time. During long tasks, some agents also get a timestamp after a tool call, at most once every ten minutes. These updates measure time from the user’s last message or session start. Run `date` if you need the exact current time.
- The `born` date records when this agent first used ai-timesense. It survives model upgrades and is independent of the model’s release date and training cutoff.
- Mention timing only when it matters to the user.
