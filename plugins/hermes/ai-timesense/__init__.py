"""Hermes Agent plugin adapter for ai-timesense.

Runs in-process on ``pre_llm_call`` (no subprocess overhead).

Hermes persists ``pre_llm_call`` context in its ``api_content`` sidecar across
turns for prompt-cache stability in standard API modes, so we default to
persisted/adaptive mode (0 tokens on rapid turns < 5m, periodic 30m re-anchor).
Set ``AI_TIMESENSE_HERMES_EPHEMERAL=1`` only if running in a stateless API mode
(such as ``codex_app_server``) where prior turn context is not replayed.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from . import timesense_core as _core
except ImportError:
    import timesense_core as _core  # type: ignore


def _on_pre_llm_call(**kwargs):
    try:
        session_id = kwargs.get("session_id") or kwargs.get("task_id")
        if session_id is not None:
            session_id = str(session_id)

        is_subagent = bool(kwargs.get("parent_session_id"))
        ephemeral = os.environ.get("AI_TIMESENSE_HERMES_EPHEMERAL", "").lower() in ("1", "true", "yes")

        msg = _core.evaluate(
            event="turn",
            agent="hermes",
            session_id=session_id,
            ephemeral=ephemeral,
            is_subagent=is_subagent,
        )
        if msg:
            return {"context": msg}
    except Exception:
        # Fail open: never block a turn on a clock plugin error.
        return None
    return None


def register(ctx):
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    skill_md = Path(__file__).resolve().parent / "skills" / "ai-timesense" / "SKILL.md"
    if skill_md.is_file() and hasattr(ctx, "register_skill"):
        ctx.register_skill("ai-timesense", skill_md)
