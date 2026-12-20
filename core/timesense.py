#!/usr/bin/env python3
"""ai-timesense: a background clock for AI agents.

Every user turn gets one line with the current day, date, time and part of the
day. When an hour or more has passed since the last message in the session, or
the calendar day has changed, the line also says how long it has been and when
that message was, so "let's pick this up tomorrow" resolves on its own.

Zero third-party dependencies (Python 3.9+ standard library only).

    python3 timesense.py hook --agent claude|codex|antigravity|hermes [--event session_start|turn]
    python3 timesense.py version
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

VERSION = "0.2.0"
GAP_SECONDS = 60 * 60  # Mention the gap from an hour up, or whenever the day changed.
FORGET_DAYS = 30  # Session files idle this long are deleted at the next session start.
PERIODS = (
    (5, 12, "morning"),
    (12, 17, "afternoon"),
    (17, 22, "evening"),
)


def time_period(hour: int) -> str:
    for start, end, name in PERIODS:
        if start <= hour < end:
            return name
    return "night"


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total < 60:
        return f"{total}s"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, rem_min = divmod(minutes, 60)
    if hours < 48:
        return f"{hours}h{rem_min}m" if rem_min else f"{hours}h"
    days, rem_hours = divmod(hours, 24)
    return f"{days}d{rem_hours}h" if rem_hours else f"{days}d"


def _dir_writable(path: Path) -> bool:
    probe = path
    while not probe.exists():
        if probe.parent == probe:
            return False
        probe = probe.parent
    return os.access(probe, os.W_OK)


def default_state_dir() -> Path:
    """One state location for every harness, so hooks and manual runs agree."""
    explicit = os.environ.get("AI_TIMESENSE_STATE_DIR")
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "ai-timesense"
    default_dir = Path.home() / ".local" / "state" / "ai-timesense"
    if _dir_writable(default_dir):
        return default_dir
    # Only for a read-only $HOME: use the harness's plugin data dir instead.
    plugin_data = os.environ.get("PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    if plugin_data:
        p = Path(plugin_data).expanduser()
        return p if p.name == "ai-timesense" else p / "ai-timesense"
    return default_dir


def _now_local(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now().astimezone()
    return now if now.tzinfo is not None else now.astimezone()


def _parse_iso(value: Any) -> dt.datetime | None:
    """The only timestamp parser: accepts a trailing Z (Python 3.9 doesn't)."""
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def stamp(now: dt.datetime) -> str:
    tz = now.tzname() or now.strftime("%z")
    return f"{now:%a %Y-%m-%d %H:%M} {tz} ({time_period(now.hour)})"


def _gap_note(prev: dt.datetime, prev_event: str, now: dt.datetime) -> str | None:
    """How long since the last message, when it is an hour or more or another day."""
    local_prev = prev.astimezone(now.tzinfo)
    days = (now.date() - local_prev.date()).days
    gap = (now - prev).total_seconds()
    if days < 1 and gap < GAP_SECONDS:
        return None
    since = "the session started" if prev_event == "session_start" else "your last message"
    when = f"{local_prev:%H:%M}, {time_period(local_prev.hour)}"
    if days == 1:
        return f"new day · {format_duration(gap)} since {since} (yesterday {local_prev:%a} {when})"
    if days > 1:
        return f"new day · {format_duration(gap)} since {since} ({local_prev:%a %b} {local_prev.day} {when})"
    return f"{format_duration(gap)} since {since} ({when})"


def _session_file(state_dir: Path, agent: str, session_id: str | None, cwd: str | None) -> Path:
    # One small file per session: a session's turns arrive one at a time, so no
    # two writers ever share a file and no lock is needed.
    key = f"{agent}:{session_id or cwd or 'default'}"
    return state_dir / "sessions" / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:24] + ".json")


def _read_last(path: Path) -> tuple[dt.datetime | None, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "turn"
    if not isinstance(data, dict):
        return None, "turn"
    return _parse_iso(data.get("last")), str(data.get("event") or "turn")


def _write_last(path: Path, now: dt.datetime, event: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".timesense-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"last": now.isoformat(), "event": event}, fh)
        os.replace(tmp, path)
    except OSError:
        pass  # Fail open: a clock must never block a turn.


def _forget_idle_sessions(sessions_dir: Path, now: dt.datetime) -> None:
    cutoff = now.timestamp() - FORGET_DAYS * 86400
    try:
        for f in sessions_dir.glob("*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink()
    except OSError:
        pass


def evaluate(
    event: str = "turn",
    agent: str = "generic",
    session_id: str | None = None,
    cwd: str | None = None,
    now: dt.datetime | None = None,
    state_dir: Path | None = None,
) -> str:
    """The clock line for this event, recording it as the session's latest."""
    current = _now_local(now)
    path = _session_file(state_dir or default_state_dir(), agent, session_id, cwd)
    if event == "session_start":
        _forget_idle_sessions(path.parent, current)
    prev, prev_event = _read_last(path)
    _write_last(path, current, event)

    parts = [stamp(current)]
    if prev is None:
        parts.append("new session")
    else:
        note = _gap_note(prev, prev_event, current)
        if note:
            parts.append(note)
    return "[timesense: " + " · ".join(parts) + "]"


def _read_stdin_json() -> dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _first_str(payload: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def handle_hook(agent: str, event: str | None = None) -> int:
    try:
        payload = _read_stdin_json()
        if agent == "antigravity" and event != "session_start":
            # PreInvocation fires before every model call in a turn; stamp the first only.
            if payload.get("invocationNum") not in (None, 0):
                print("{}")
                return 0
        if event is None:
            raw = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").lower()
            event = "session_start" if raw.replace("_", "") == "sessionstart" else "turn"
        workspaces = payload.get("workspacePaths")
        cwd = _first_str(payload, "cwd") or (
            workspaces[0] if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str) else None
        )
        msg = evaluate(
            event=event,
            agent=agent,
            session_id=_first_str(payload, "session_id", "sessionId", "conversationId", "conversation_id"),
            cwd=cwd,
        )
        if agent == "antigravity":
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
        elif agent == "hermes":
            print(json.dumps({"context": msg}))
        else:
            print(msg)  # Claude Code and Codex inject plain stdout.
    except Exception:
        if agent in ("antigravity", "hermes"):
            print("{}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="timesense", description="Background clock for AI agents")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_hook = sub.add_parser("hook", help="Handle a hook event read from stdin")
    p_hook.add_argument("--agent", choices=("claude", "codex", "antigravity", "hermes", "generic"), default="generic")
    p_hook.add_argument("--event", choices=("session_start", "turn"), default=None)
    sub.add_parser("version", help="Print version")
    args = parser.parse_args(argv)
    if args.cmd == "hook":
        return handle_hook(args.agent, args.event)
    print(VERSION)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
