#!/usr/bin/env python3
"""ai-timesense: a background clock for AI agents.

Every user turn gets one line with the current day, date, time and part of the
day. When an hour or more has passed since the last message in the session, or
the calendar day has changed, the line also says how long it has been and when
that message was, so "let's pick this up tomorrow" resolves on its own.

During long work inside one turn, a fresh line follows a tool call whenever ten
minutes have passed since the last one. New sessions and new days also give the
agent's age: the time since its time sense first started, kept for good.

Zero third-party dependencies (Python 3.9+ standard library only).

    python3 timesense.py hook --agent claude|codex|antigravity|hermes [--event session_start|turn|tool]
    python3 timesense.py birthday NAME [--set YYYY-MM-DD[THH:MM]]
    python3 timesense.py version
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

VERSION = "0.3.0"
GAP_SECONDS = 60 * 60  # Mention the gap from an hour up, or whenever the day changed.
WORK_STAMP_SECONDS = 10 * 60  # Inside one turn, restamp after tool calls at most this often.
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


def _user_tz() -> tuple[dt.tzinfo | None, str | None]:
    """The zone named by AI_TIMESENSE_TZ, or None for the machine's own zone."""
    name = os.environ.get("AI_TIMESENSE_TZ", "").strip()
    if not name:
        return None, None
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name), None
    except Exception:  # Unknown key, malformed key, or no tz database on this machine.
        return None, f"unknown AI_TIMESENSE_TZ {name!r}, showing this machine's zone"


def _now_local(now: dt.datetime | None = None, tz: dt.tzinfo | None = None) -> dt.datetime:
    if now is None:
        now = dt.datetime.now().astimezone()
    elif now.tzinfo is None:
        now = now.astimezone()
    return now.astimezone(tz) if tz is not None else now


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


def _since(prev_event: str) -> str:
    return "the session started" if prev_event == "session_start" else "your last message"


def _gap_note(prev: dt.datetime, prev_event: str, now: dt.datetime) -> str | None:
    """How long since the last message, when it is an hour or more or another day."""
    local_prev = prev.astimezone(now.tzinfo)
    days = (now.date() - local_prev.date()).days
    gap = (now - prev).total_seconds()
    if days < 1 and gap < GAP_SECONDS:
        return None
    since = _since(prev_event)
    when = f"{local_prev:%H:%M}, {time_period(local_prev.hour)}"
    if days == 1:
        return f"new day · {format_duration(gap)} since {since} (yesterday {local_prev:%a} {when})"
    if days > 1:
        return f"new day · {format_duration(gap)} since {since} ({local_prev:%a %b} {local_prev.day} {when})"
    return f"{format_duration(gap)} since {since} ({when})"


def _work_note(prev: dt.datetime, prev_event: str, now: dt.datetime) -> str:
    """How long the agent has been working since the user last spoke."""
    local_prev = prev.astimezone(now.tzinfo)
    day = "" if local_prev.date() == now.date() else f"{local_prev:%a} "
    return f"{format_duration((now - prev).total_seconds())} since {_since(prev_event)} ({day}{local_prev:%H:%M})"


def _session_file(state_dir: Path, agent: str, session_id: str | None, cwd: str | None) -> Path:
    # One small file per session: a session's turns arrive one at a time, so no
    # two writers ever share a file and no lock is needed.
    key = f"{agent}:{session_id or cwd or 'default'}"
    return state_dir / "sessions" / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:24] + ".json")


def _read_session(path: Path) -> tuple[dt.datetime | None, str, dt.datetime | None]:
    """(time of the user's last message, its event, time of the last stamp of any kind)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "turn", None
    if not isinstance(data, dict):
        return None, "turn", None
    last = _parse_iso(data.get("last"))
    return last, str(data.get("event") or "turn"), _parse_iso(data.get("stamped")) or last


def _write_json(path: Path, data: dict[str, Any], replace: bool = True) -> None:
    """Write atomically. With replace=False an existing file is left untouched."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".timesense-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        if replace:
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)  # Atomic create-if-absent: never clobbers, never half-written.
            except FileExistsError:
                pass
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_session(path: Path, last: dt.datetime | None, event: str, stamped: dt.datetime) -> None:
    try:
        _write_json(path, {"last": last.isoformat() if last else None, "event": event, "stamped": stamped.isoformat()})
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


def life_name(agent: str) -> str:
    """Whose life clock this is: AI_TIMESENSE_NAME, or else the harness name."""
    return os.environ.get("AI_TIMESENSE_NAME", "").strip() or agent


def _life_file(state_dir: Path, name: str) -> Path:
    # Kept apart from sessions/ so idle-session cleanup can never reach it.
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:64] or "agent"
    return state_dir / "life" / f"{safe}.json"


def _read_birthday(path: Path) -> dt.datetime | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _parse_iso(data.get("born")) if isinstance(data, dict) else None


def _birthday(path: Path, now: dt.datetime) -> dt.datetime | None:
    """The recorded birthday, recording now as the birthday if there is none yet.

    An existing file is never rewritten here, even when it can't be read: losing a
    birthday is worse than not showing an age. `birthday NAME --set` is the only way
    to change one.
    """
    if not path.exists():
        try:
            _write_json(path, {"born": now.isoformat()}, replace=False)
        except OSError:
            return None
    return _read_birthday(path)


def _anniversary(born: dt.date, years: int) -> dt.date:
    try:
        return born.replace(year=born.year + years)
    except ValueError:  # Born Feb 29; the anniversary falls on Feb 28 in other years.
        return born.replace(year=born.year + years, day=28)


def _age_span(born_day: dt.date, today: dt.date) -> str | None:
    """Calendar age such as "47d" or "2y 13d"; None on the birthday itself."""
    days = (today - born_day).days
    if days <= 0:
        return None
    years = today.year - born_day.year - ((today.month, today.day) < (born_day.month, born_day.day))
    if years == 0:
        return f"{days}d"
    rest = (today - _anniversary(born_day, years)).days
    return f"{years}y {rest}d" if rest else f"{years}y"


def format_age(born: dt.datetime, now: dt.datetime) -> str:
    born_day = born.astimezone(now.tzinfo).date()
    span = _age_span(born_day, now.date())
    return f"age {span} (born {born_day:%a %Y-%m-%d})" if span else "born today"


def evaluate(
    event: str = "turn",
    agent: str = "generic",
    session_id: str | None = None,
    cwd: str | None = None,
    now: dt.datetime | None = None,
    state_dir: Path | None = None,
) -> str:
    """The clock line for this event, or "" when a tool event has nothing new to say.

    session_start and turn events record the user's latest message. tool events
    (after tool calls inside a turn) only restamp, at most every WORK_STAMP_SECONDS.
    """
    tz, tz_problem = _user_tz()
    current = _now_local(now, tz)
    root = state_dir or default_state_dir()
    path = _session_file(root, agent, session_id, cwd)
    last, last_event, stamped = _read_session(path)
    if event == "session_start" or stamped is None:
        # Hermes and Antigravity send no session_start, so a session's first stamp counts too.
        _forget_idle_sessions(path.parent, current)

    parts = [stamp(current)]
    show_age = False
    if event == "tool":
        if stamped is not None and (current - stamped).total_seconds() < WORK_STAMP_SECONDS:
            return ""
        _write_session(path, last, last_event, current)
        if last is not None:
            parts.append(_work_note(last, last_event, current))
    else:
        _write_session(path, current, event, current)
        if last is None:
            parts.append("new session")
            show_age = True
        else:
            note = _gap_note(last, last_event, current)
            if note:
                parts.append(note)
            show_age = last.astimezone(current.tzinfo).date() != current.date()
    if show_age:
        born = _birthday(_life_file(root, life_name(agent)), current)
        if born is not None:
            parts.append(format_age(born, current))
    if tz_problem:
        parts.append(tz_problem)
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


def _event_from_payload(payload: dict[str, Any]) -> str:
    raw = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").lower().replace("_", "")
    return {"sessionstart": "session_start", "posttooluse": "tool"}.get(raw, "turn")


def handle_hook(agent: str, event: str | None = None) -> int:
    try:
        payload = _read_stdin_json()
        if event is None:
            event = _event_from_payload(payload)
        if agent == "antigravity" and event != "session_start" and payload.get("invocationNum") not in (None, 0):
            event = "tool"  # invocationNum is 0 for the user's turn and counts up per model call after it.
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
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]} if msg else {}))
        elif agent == "hermes":
            print(json.dumps({"context": msg} if msg else {}))
        elif not msg:
            pass
        elif agent == "codex" or event == "tool":
            # Codex treats a clock line starting with "[" as JSON.
            hook_event = {"session_start": "SessionStart", "turn": "UserPromptSubmit", "tool": "PostToolUse"}[event]
            print(json.dumps({"hookSpecificOutput": {"hookEventName": hook_event, "additionalContext": msg}}))
        else:
            print(msg)
    except Exception:
        if agent in ("antigravity", "hermes"):
            print("{}")
    return 0


def _parse_when(value: str, tz: dt.tzinfo | None) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date or date and time: {value!r} (use YYYY-MM-DD or YYYY-MM-DDTHH:MM)")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz) if tz is not None else parsed.astimezone()
    return parsed


def handle_birthday(name: str, when: str | None) -> int:
    tz, _ = _user_tz()
    path = _life_file(default_state_dir(), name)
    if when is not None:
        try:
            born = _parse_when(when, tz)
        except argparse.ArgumentTypeError as exc:
            print(exc, file=sys.stderr)
            return 2
        _write_json(path, {"born": born.isoformat()})
    born = _read_birthday(path)
    if born is None:
        state = "unreadable" if path.exists() else "not recorded yet"
        print(f"{name}: birthday {state} ({path})")
        return 0 if not path.exists() else 1
    now = _now_local(None, tz)
    local_born = born.astimezone(now.tzinfo)
    print(f"{name}: born {local_born:%a %Y-%m-%d %H:%M %Z}, age {_age_span(local_born.date(), now.date()) or '0d'} ({path})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="timesense", description="Background clock for AI agents")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_hook = sub.add_parser("hook", help="Handle a hook event read from stdin")
    p_hook.add_argument("--agent", choices=("claude", "codex", "antigravity", "hermes", "generic"), default="generic")
    p_hook.add_argument("--event", choices=("session_start", "turn", "tool"), default=None)
    p_birth = sub.add_parser("birthday", help="Show or set an agent's birthday")
    p_birth.add_argument("name", help="claude, codex, antigravity, hermes, or the AI_TIMESENSE_NAME in use")
    p_birth.add_argument("--set", dest="when", metavar="YYYY-MM-DD[THH:MM]", help="Replace the recorded birthday")
    sub.add_parser("version", help="Print version")
    args = parser.parse_args(argv)
    if args.cmd == "hook":
        return handle_hook(args.agent, args.event)
    if args.cmd == "birthday":
        return handle_birthday(args.name, args.when)
    print(VERSION)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
