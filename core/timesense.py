#!/usr/bin/env python3
"""ai-timesense: lightweight, adaptive temporal awareness for AI coding agents.

Zero third-party dependencies (Python 3 stdlib only).

Tracks per-session chronology, inter-turn durations, day/period rollovers, and
work cadence in a tiny atomic, lock-protected JSON state file so agents gain a
background sense of time without wasting tokens on redundant timestamps.

CLI usage (called by harness hooks):
    python3 timesense.py hook --agent claude|codex|antigravity|hermes [--event ...] [--ephemeral]
    python3 timesense.py status [--session ID] [--agent AGENT] [--json]
    python3 timesense.py reset [--session ID | --all] [--agent AGENT]
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None  # type: ignore[assignment]

VERSION = "0.1.0"

# Thresholds (seconds) for adaptive density in persisted-history harnesses.
RAPID_TURN_SECONDS = 5 * 60          # < 5m: silent (0 tokens) if same day & period
REANCHOR_SECONDS = 30 * 60           # Re-anchor sustained rapid bursts every 30m
SHORT_GAP_SECONDS = 60 * 60          # 5m..60m: compact delta only (+23m · 14:23 CST)
CLOCK_BACKWARD_TOLERANCE = 60.0      # >1m backward jump triggers clock shift notice
MAX_GAP_SAMPLES = 20                 # Ring buffer per session for cadence estimation
BURST_MEDIAN_SECONDS = 150           # <= 2.5m median gap = active burst
BREAK_GAP_SECONDS = 4 * 60 * 60      # >= 4h gap = notable break (excluded from active cadence)
STALE_SESSION_DAYS = 90              # Auto-prune sessions older than 90 days
MAX_GLOBAL_SESSIONS = 200            # Hard cap to keep state file tiny
MAX_RECENT_DAYS = 14                 # Keep 14 days of session counts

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


def _dir_writable(path: Path) -> bool:
    probe = path
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            return False
        probe = parent
    return os.access(probe, os.W_OK)


def default_state_dir() -> Path:
    explicit = os.environ.get("AI_TIMESENSE_STATE_DIR")
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "ai-timesense"
    default_dir = Path.home() / ".local" / "state" / "ai-timesense"
    if _dir_writable(default_dir):
        return default_dir
    # Fall back to harness plugin data dir only when standard $HOME state dir is unwritable
    # (e.g., sandboxed/read-only $HOME), avoiding double-nesting "ai-timesense/ai-timesense".
    plugin_data = os.environ.get("PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    if plugin_data:
        p = Path(plugin_data).expanduser()
        return p if p.name == "ai-timesense" else p / "ai-timesense"
    return default_dir


def state_path(state_dir: Path | None = None) -> Path:
    return (state_dir or default_state_dir()) / "state.json"


def _now_local(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now().astimezone()
    if now.tzinfo is None:
        return now.astimezone()
    return now


def _parse_iso(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.astimezone()
        return parsed
    except (ValueError, TypeError):
        return None


def _ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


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


def _short_tz(now: dt.datetime) -> str:
    return now.tzname() or now.strftime("%z")


def _full_stamp(now: dt.datetime) -> str:
    return f"{now:%a %Y-%m-%d %H:%M} {_short_tz(now)} ({time_period(now.hour)})"


def _short_ref(prev: dt.datetime, now: dt.datetime) -> str:
    local_prev = prev.astimezone(now.tzinfo)
    period = time_period(local_prev.hour)
    if local_prev.date() == now.date():
        return f"{local_prev:%H:%M} {period}"
    if (now.date() - local_prev.date()).days == 1:
        return f"{local_prev:%a %H:%M} {period}"
    return f"{local_prev:%a %b} {local_prev.day}, {period}"


def _empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "sessions": {},
        "global": {
            "last_seen_at": None,
            "last_session_id": None,
            "daily_sessions": {},
        },
    }


class _LockedState:
    """Write access to state.json. Only _state_lock creates one, so every
    read-modify-write cycle happens inside the lock:

        with _state_lock(path) as st:
            state = st.load()
            ...
            st.save(state)
    """

    def __init__(self, path: Path, locked: bool) -> None:
        self.path = path
        self.locked = locked

    def load(self) -> dict[str, Any]:
        return load_state(self.path)

    def save(self, state: dict[str, Any]) -> None:
        _write_state(self.path, state)


@contextlib.contextmanager
def _state_lock(path: Path, timeout: float = 1.0):
    """Advisory file lock around state.json read-modify-write cycles (fails open on timeout)."""
    lock_path = path.with_suffix(path.suffix + ".lock")
    fh = None
    locked = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+", encoding="utf-8")
        deadline = time.monotonic() + timeout
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                elif msvcrt is not None:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
    except OSError:
        pass  # Fail open: no lock file, run unlocked.
    try:
        yield _LockedState(path, locked)
    finally:
        if fh is not None:
            if locked:
                try:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    elif msvcrt is not None:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_state()
        data.setdefault("version", 1)
        if not isinstance(data.get("sessions"), dict):
            data["sessions"] = {}
        if not isinstance(data.get("global"), dict):
            data["global"] = {}
        g = data["global"]
        if not isinstance(g.get("last_seen_at"), str):
            g["last_seen_at"] = None
        if not isinstance(g.get("last_session_id"), str):
            g["last_session_id"] = None
        if not isinstance(g.get("daily_sessions"), dict):
            g["daily_sessions"] = {}
        return data
    except (OSError, json.JSONDecodeError, ValueError):
        return _empty_state()


def _write_state(path: Path, state: dict[str, Any]) -> None:
    """Atomic write. Call only through _LockedState.save."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".timesense-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, separators=(",", ":"), sort_keys=True)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        # Fail open: never block an agent turn because of state storage issues.
        pass


def _session_sort_epoch(kv: tuple[str, Any]) -> float:
    rec = kv[1]
    if not isinstance(rec, dict):
        return float("-inf")
    parsed = _parse_iso(rec.get("last_turn_at") or rec.get("started_at"))
    return parsed.timestamp() if parsed is not None else float("-inf")


def _prune_state(state: dict[str, Any], now: dt.datetime) -> None:
    cutoff = now - dt.timedelta(days=STALE_SESSION_DAYS)
    sessions: dict[str, Any] = state.get("sessions", {})
    stale_keys = []
    for sid, rec in sessions.items():
        if not isinstance(rec, dict):
            stale_keys.append(sid)
            continue
        last_dt = _parse_iso(rec.get("last_turn_at") or rec.get("started_at"))
        if last_dt is not None and last_dt < cutoff:
            stale_keys.append(sid)
    for sid in stale_keys:
        sessions.pop(sid, None)

    if len(sessions) > MAX_GLOBAL_SESSIONS:
        ordered = sorted(sessions.items(), key=_session_sort_epoch, reverse=True)
        state["sessions"] = dict(ordered[:MAX_GLOBAL_SESSIONS])

    daily: dict[str, Any] = state.get("global", {}).get("daily_sessions", {})
    day_cutoff = (now.date() - dt.timedelta(days=MAX_RECENT_DAYS)).isoformat()
    cleaned_daily: dict[str, int] = {}
    for k, v in daily.items():
        if isinstance(k, str) and k >= day_cutoff:
            try:
                cleaned_daily[k] = int(v)
            except (TypeError, ValueError):
                pass
    state["global"]["daily_sessions"] = cleaned_daily


def _cadence_note(gaps: list[float], latest_gap: float | None) -> str | None:
    """Return a short periodicity descriptor only when there's enough active-turn signal."""
    if len(gaps) < 5:
        return None
    recent = gaps[-6:]
    med = statistics.median(recent)
    if latest_gap is not None and latest_gap >= BREAK_GAP_SECONDS and med < SHORT_GAP_SECONDS:
        return f"resumed from pause (prev cadence ~{format_duration(med)})"
    if med <= BURST_MEDIAN_SECONDS:
        return f"active burst (~{format_duration(med)}/turn)"
    if med >= 30 * 60:
        return f"async pace (~{format_duration(med)}/turn)"
    return None


def _session_key(session_id: str | None, agent: str, cwd: str | None) -> str:
    if session_id:
        return f"{agent}:{session_id}"
    if cwd:
        return f"{agent}:cwd:{cwd}"
    return f"{agent}:default"


def _matches_session(key: str, session_id: str, agent: str | None = None) -> bool:
    if key == session_id:
        return True
    if agent and agent != "generic":
        return key == f"{agent}:{session_id}"
    _, sep, rest = key.partition(":")
    return bool(sep) and rest == session_id


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_gaps(value: Any) -> list[float]:
    if not isinstance(value, list):
        return []
    out: list[float] = []
    for item in value:
        try:
            f = float(item)
            if f >= 0.0:
                out.append(f)
        except (TypeError, ValueError):
            pass
    return out[-MAX_GAP_SAMPLES:]


def evaluate(
    *,
    event: str = "turn",
    agent: str = "generic",
    session_id: str | None = None,
    cwd: str | None = None,
    ephemeral: bool = False,
    is_subagent: bool = False,
    now: dt.datetime | None = None,
    state_dir: Path | None = None,
    persist: bool = True,
) -> str | None:
    """Compute the minimal timesense message for this lifecycle event.

    Returns None when emitting nothing is optimal (rapid turn in a persisted-history
    harness with no day/period change and within the 30m re-anchor window).
    """
    current = _now_local(now)
    path = state_path(state_dir)

    with _state_lock(path) as st:
        state = st.load()
        key = _session_key(session_id, agent, cwd)
        sessions = state["sessions"]
        glob = state["global"]

        today_str = current.date().isoformat()
        period = time_period(current.hour)

        rec = sessions.get(key)
        if not isinstance(rec, dict):
            rec = None

        if rec is None:
            prev_global_dt = _parse_iso(glob.get("last_seen_at"))
            daily = glob["daily_sessions"]
            daily_count = _safe_int(daily.get(today_str, 0))
            if not is_subagent:
                daily_count += 1
                daily[today_str] = daily_count

            rec = {
                "agent": agent,
                "started_at": current.isoformat(),
                "last_turn_at": current.isoformat() if event != "session_start" else None,
                "last_anchor_at": current.isoformat() if event == "session_start" else None,
                "last_emitted_at": current.isoformat(),
                "turn_count": 0 if event == "session_start" else 1,
                "last_period": period,
                "last_date": today_str,
                "gaps": [],
            }
            sessions[key] = rec
            if not is_subagent:
                glob["last_seen_at"] = current.isoformat()
                glob["last_session_id"] = key

            parts = [_full_stamp(current), "new session"]
            if not is_subagent and daily_count > 1:
                parts.append(f"{_ordinal(daily_count)} session today")
            if not is_subagent and prev_global_dt is not None:
                global_gap = (current - prev_global_dt).total_seconds()
                if global_gap >= SHORT_GAP_SECONDS:
                    parts.append(
                        f"last active {format_duration(global_gap)} ago ({_short_ref(prev_global_dt, current)})"
                    )

            _prune_state(state, current)
            if persist:
                st.save(state)
            return f"[timesense: {' · '.join(parts)}]"

        # Existing session.
        prev_dt = _parse_iso(rec.get("last_turn_at") or rec.get("started_at"))
        started_dt = _parse_iso(rec.get("started_at")) or current
        prev_local = prev_dt.astimezone(current.tzinfo) if prev_dt is not None else None
        prev_date = prev_local.date().isoformat() if prev_local is not None else (
            rec.get("last_date") if isinstance(rec.get("last_date"), str) else today_str
        )
        prev_period = (
            rec.get("last_period")
            if isinstance(rec.get("last_period"), str) and rec.get("last_period")
            else (time_period(prev_local.hour) if prev_local is not None else period)
        )
        gaps = _safe_gaps(rec.get("gaps"))

        if event == "session_start":
            # Resumed session start event: anchor current date/period so the immediately
            # following prompt does not emit a duplicate rollover banner.
            if prev_dt is not None:
                gap = max(0.0, (current - prev_dt).total_seconds())
                msg = (
                    f"[timesense: {_full_stamp(current)} · resumed session "
                    f"(+{format_duration(gap)} since {_short_ref(prev_dt, current)})]"
                )
            else:
                msg = f"[timesense: {_full_stamp(current)} · resumed session]"

            rec["last_anchor_at"] = current.isoformat()
            rec["last_emitted_at"] = current.isoformat()
            rec["last_date"] = today_str
            rec["last_period"] = period
            if not is_subagent:
                glob["last_seen_at"] = current.isoformat()
                glob["last_session_id"] = key
            _prune_state(state, current)
            if persist:
                st.save(state)
            return msg

        # Normal turn event.
        first_turn_after_start = rec.get("last_turn_at") is None
        anchor_dt = _parse_iso(rec.get("last_anchor_at"))
        last_emitted_dt = _parse_iso(rec.get("last_emitted_at") or rec.get("started_at"))

        turn_count = _safe_int(rec.get("turn_count", 0)) + 1
        raw_gap = (current - prev_dt).total_seconds() if prev_dt is not None else 0.0
        clock_backward = prev_dt is not None and raw_gap < -CLOCK_BACKWARD_TOLERANCE
        gap = max(0.0, raw_gap)

        # Keep active-cadence gaps clean: exclude large breaks and backward jumps.
        prev_gaps = list(gaps)
        if not first_turn_after_start and prev_dt is not None and not clock_backward and gap < BREAK_GAP_SECONDS:
            gaps.append(gap)
            if len(gaps) > MAX_GAP_SAMPLES:
                gaps = gaps[-MAX_GAP_SAMPLES:]

        rec["last_turn_at"] = current.isoformat()
        rec["last_anchor_at"] = None
        rec["turn_count"] = turn_count
        rec["last_period"] = period
        rec["last_date"] = today_str
        rec["gaps"] = gaps
        if not is_subagent:
            glob["last_seen_at"] = current.isoformat()
            glob["last_session_id"] = key

        # Suppress immediate follow-up right after SessionStart (new or resumed) if persisted.
        if (
            anchor_dt is not None
            and not ephemeral
            and not clock_backward
            and 0.0 <= (current - anchor_dt).total_seconds() < RAPID_TURN_SECONDS
        ):
            anchor_local = anchor_dt.astimezone(current.tzinfo)
            if current.date() == anchor_local.date() and period == time_period(anchor_local.hour):
                _prune_state(state, current)
                if persist:
                    st.save(state)
                return None

        if prev_local is not None:
            date_diff = (current.date() - prev_local.date()).days
        else:
            try:
                date_diff = (current.date() - dt.date.fromisoformat(prev_date)).days if prev_date else 0
            except (ValueError, TypeError):
                date_diff = 0

        period_changed = period != prev_period
        session_age = max(0.0, (current - started_dt).total_seconds())
        since_emitted = max(0.0, (current - last_emitted_dt).total_seconds()) if last_emitted_dt else 0.0

        cadence_source = prev_gaps if gap >= BREAK_GAP_SECONDS else gaps
        cadence = _cadence_note(cadence_source, gap if not first_turn_after_start else None)
        origin_label = "session start" if first_turn_after_start else "last msg"

        msg: str | None = None
        parts: list[str] = []

        if clock_backward or date_diff < 0:
            parts.append(_full_stamp(current))
            parts.append("clock shift detected")
        elif date_diff == 1:
            parts.append(_full_stamp(current))
            if prev_dt is not None:
                parts.append(
                    f"NEW DAY (tomorrow from {origin_label}: {_short_ref(prev_dt, current)}, +{format_duration(gap)})"
                )
            else:
                parts.append("NEW DAY")
        elif date_diff >= 2:
            parts.append(_full_stamp(current))
            if prev_dt is not None:
                parts.append(f"+{format_duration(gap)} since {origin_label} ({_short_ref(prev_dt, current)})")
            else:
                parts.append(f"+{date_diff}d")
        elif gap >= SHORT_GAP_SECONDS or period_changed:
            parts.append(_full_stamp(current))
            if prev_dt is not None and gap >= RAPID_TURN_SECONDS:
                period_suffix = f" ({prev_period})" if period_changed else ""
                parts.append(f"+{format_duration(gap)} since {origin_label}{period_suffix}")
            elif period_changed:
                parts.append(f"entered {period} (was {prev_period})")
        elif gap >= RAPID_TURN_SECONDS:
            if ephemeral:
                parts.append(f"{current:%a %H:%M} {_short_tz(current)} ({period})")
                parts.append(f"+{format_duration(gap)} since {origin_label}")
            else:
                msg = f"[timesense: +{format_duration(gap)} · {current:%H:%M} {_short_tz(current)}]"
        else:
            # Rapid turn (< 5 min), same day, same period.
            if not ephemeral:
                if since_emitted >= REANCHOR_SECONDS:
                    msg = f"[timesense: {current:%H:%M} {_short_tz(current)} · active {format_duration(since_emitted)} since last tag]"
                else:
                    msg = None
            else:
                parts.append(f"{current:%a %H:%M} {_short_tz(current)} ({period})")
                parts.append(f"+{format_duration(gap)}" if gap >= 15 else "continuous")

        if parts:
            if ephemeral and session_age >= SHORT_GAP_SECONDS:
                parts.append(f"session {format_duration(session_age)} old, {turn_count} turns")
            elif ephemeral and turn_count > 1:
                parts.append(f"turn {turn_count}")

            if cadence and (ephemeral or gap >= BREAK_GAP_SECONDS or date_diff >= 1):
                parts.append(cadence)

            msg = f"[timesense: {' · '.join(parts)}]"

        if msg is not None:
            rec["last_emitted_at"] = current.isoformat()

        _prune_state(state, current)
        if persist:
            st.save(state)
        return msg


def status_summary(session_id: str | None = None, agent: str = "generic", state_dir: Path | None = None) -> dict[str, Any]:
    now = _now_local()
    path = state_path(state_dir)
    state = load_state(path)
    glob = state.get("global", {})
    today_str = now.date().isoformat()

    sessions = state.get("sessions", {})
    active = None
    if session_id:
        for k, v in sessions.items():
            if isinstance(v, dict) and _matches_session(k, session_id, agent):
                active = (k, v)
                break
    elif agent and agent != "generic":
        prefix = f"{agent}:"
        matching = [(k, v) for k, v in sessions.items() if k.startswith(prefix) and isinstance(v, dict)]
        if matching:
            matching.sort(key=_session_sort_epoch, reverse=True)
            active = matching[0]
    elif glob.get("last_session_id") in sessions and isinstance(sessions[glob["last_session_id"]], dict):
        k = glob["last_session_id"]
        active = (k, sessions[k])

    out: dict[str, Any] = {
        "now": _full_stamp(now),
        "state_file": str(path),
        "tracked_sessions": len(sessions),
        "sessions_today": _safe_int(glob.get("daily_sessions", {}).get(today_str, 0)),
        "active_session": None,
    }
    if active:
        k, rec = active
        started = _parse_iso(rec.get("started_at"))
        last_turn = _parse_iso(rec.get("last_turn_at"))
        gaps = _safe_gaps(rec.get("gaps"))
        out["active_session"] = {
            "key": k,
            "turn_count": _safe_int(rec.get("turn_count", 0)),
            "session_age": format_duration((now - started).total_seconds()) if started else None,
            "since_last_turn": format_duration((now - last_turn).total_seconds()) if last_turn else None,
            "cadence": _cadence_note(gaps, None),
            "started_at": rec.get("started_at"),
            "last_turn_at": rec.get("last_turn_at"),
        }
    return out


def reset_state(
    session_id: str | None = None,
    reset_all: bool = False,
    agent: str = "generic",
    state_dir: Path | None = None,
) -> str:
    path = state_path(state_dir)
    with _state_lock(path) as st:
        if reset_all or not session_id:
            if path.exists():
                path.unlink()
            return f"Removed {path}"
        state = st.load()
        removed = [
            k for k in list(state["sessions"].keys())
            if _matches_session(k, session_id, agent)
        ]
        for k in removed:
            state["sessions"].pop(k, None)
        if state["global"].get("last_session_id") in removed:
            state["global"]["last_session_id"] = None
        st.save(state)
        return f"Removed {len(removed)} session(s)."


def _read_stdin_json() -> dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _extract_session_id(payload: dict[str, Any]) -> str | None:
    for key in ("session_id", "sessionId", "conversationId", "conversation_id", "thread_id", "threadId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_cwd(payload: dict[str, Any]) -> str | None:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws and isinstance(ws[0], str) and ws[0].strip():
        return ws[0].strip()
    return None


def _is_subagent_payload(payload: dict[str, Any]) -> bool:
    for key in ("parent_session_id", "parentSessionId", "parent_conversation_id", "parentConversationId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return True
    return False


def _extract_event(payload: dict[str, Any], explicit: str | None) -> str:
    if explicit:
        return explicit
    raw = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").lower()
    if "sessionstart" in raw or raw == "session_start":
        return "session_start"
    return "turn"


def handle_hook(agent: str, event_override: str | None = None, ephemeral: bool = False) -> int:
    try:
        payload = _read_stdin_json()

        # Antigravity PreInvocation fires before EVERY model call within a turn.
        # Gate on invocationNum == 0 so we only evaluate once per user turn.
        if agent == "antigravity":
            inv = payload.get("invocationNum")
            raw_event = str(payload.get("hookEventName") or "")
            is_pre_inv = raw_event == "PreInvocation" or (not raw_event and event_override == "turn")
            if is_pre_inv and inv not in (None, 0):
                print("{}")
                return 0

        event = _extract_event(payload, event_override)
        session_id = _extract_session_id(payload)
        cwd = _extract_cwd(payload)
        is_subagent = _is_subagent_payload(payload)

        msg = evaluate(
            event=event,
            agent=agent,
            session_id=session_id,
            cwd=cwd,
            ephemeral=ephemeral,
            is_subagent=is_subagent,
        )

        if agent == "antigravity":
            if msg:
                print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
            else:
                print("{}")
        elif agent == "hermes":
            if msg:
                print(json.dumps({"context": msg}))
            else:
                print("{}")
        else:
            # Claude Code & Codex CLI: plain stdout is injected reliably across CLI & IDE.
            if msg:
                print(msg)
        return 0
    except Exception:
        # Never block or crash an agent turn.
        if agent in ("antigravity", "hermes"):
            print("{}")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="timesense", description="Adaptive temporal awareness for AI agents")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_hook = sub.add_parser("hook", help="Handle a lifecycle hook event from stdin")
    p_hook.add_argument("--agent", choices=("claude", "codex", "antigravity", "hermes", "generic"), default="generic")
    p_hook.add_argument("--event", choices=("session_start", "turn"), default=None)
    p_hook.add_argument("--ephemeral", action="store_true", help="Always emit a compact anchor (for stateless harnesses)")

    p_status = sub.add_parser("status", help="Show current timesense state")
    p_status.add_argument("--session", default=None)
    p_status.add_argument("--agent", default="generic")
    p_status.add_argument("--json", action="store_true")

    p_reset = sub.add_parser("reset", help="Clear stored timesense state")
    p_reset.add_argument("--session", default=None)
    p_reset.add_argument("--agent", default="generic")
    p_reset.add_argument("--all", action="store_true")

    sub.add_parser("version", help="Print version")

    args = parser.parse_args(argv)
    if args.cmd == "hook":
        return handle_hook(args.agent, args.event, ephemeral=args.ephemeral)
    if args.cmd == "status":
        info = status_summary(args.session, args.agent)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            print(f"Now:              {info['now']}")
            print(f"Sessions today:   {info['sessions_today']}")
            print(f"Tracked sessions: {info['tracked_sessions']}")
            print(f"State file:       {info['state_file']}")
            if info["active_session"]:
                s = info["active_session"]
                last_str = f"last {s['since_last_turn']} ago" if s["since_last_turn"] is not None else "no turns yet"
                print(f"Active session:   {s['key']} ({s['turn_count']} turns, age {s['session_age']}, {last_str})")
                if s["cadence"]:
                    print(f"Cadence:          {s['cadence']}")
        return 0
    if args.cmd == "reset":
        print(reset_state(args.session, args.all, args.agent))
        return 0
    if args.cmd == "version":
        print(VERSION)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
