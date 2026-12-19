"""Hermes Agent plugin adapter for ai-timesense.

Runs in-process on ``pre_llm_call``. Hermes stores what this hook returns with
the turn, so each turn keeps its own time stamp in the conversation history.
"""

from __future__ import annotations

from pathlib import Path

try:
    from . import timesense_core as _core
except ImportError:
    import timesense_core as _core  # type: ignore


def _on_pre_llm_call(**kwargs):
    try:
        session_id = kwargs.get("session_id") or kwargs.get("task_id")
        msg = _core.evaluate(
            event="turn",
            agent="hermes",
            session_id=str(session_id) if session_id is not None else None,
        )
        return {"context": msg}
    except Exception:
        return None  # Fail open: never block a turn on a clock plugin error.


def register(ctx):
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    skill_md = Path(__file__).resolve().parent / "skills" / "ai-timesense" / "SKILL.md"
    if skill_md.is_file() and hasattr(ctx, "register_skill"):
        ctx.register_skill("ai-timesense", skill_md)
