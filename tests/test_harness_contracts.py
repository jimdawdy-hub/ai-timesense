#!/usr/bin/env python3
"""Run every shipped hook the way its harness runs it.

Each harness passes different environment variables, working directories and
payloads. HARNESSES is the one place those facts live, each with the source it
was checked against. Never copy one harness's convention into another
harness's files: add or correct the fact here, with its source, and let the
test prove the manifest against it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# What each harness gives a plugin hook command. "env" maps a variable the
# harness sets to the path it points at ("plugin" = the installed plugin dir).
# "cwd" is the directory the harness runs the command in.
HARNESSES = {
    "claude": {
        "source": "Claude Code hooks reference: https://code.claude.com/docs/en/hooks",
        "plugin": ROOT / "plugins" / "claude",
        "hooks_file": ROOT / "plugins" / "claude" / "hooks" / "hooks.json",
        "env": {"CLAUDE_PLUGIN_ROOT": "plugin"},
        "cwd": "workspace",
        "events": {"SessionStart": "session_start", "UserPromptSubmit": "turn", "PostToolUse": "tool"},
        # Events whose context Claude Code reads only from hookSpecificOutput.additionalContext
        # (hooks reference, "PostToolUse decision control"); plain stdout there is not injected.
        "json_context_events": {"PostToolUse"},
    },
    "codex": {
        "source": "openai/codex codex-rs/hooks/src/engine/discovery.rs:334-339 "
        "(sets PLUGIN_ROOT, CLAUDE_PLUGIN_ROOT, PLUGIN_DATA, CLAUDE_PLUGIN_DATA; "
        "there is no CODEX_PLUGIN_ROOT)",
        "plugin": ROOT / "plugins" / "codex",
        "hooks_file": ROOT / "plugins" / "codex" / "hooks" / "hooks.json",
        "env": {
            "PLUGIN_ROOT": "plugin",
            "CLAUDE_PLUGIN_ROOT": "plugin",
            "PLUGIN_DATA": "data",
            "CLAUDE_PLUGIN_DATA": "data",
        },
        "cwd": "workspace",
        "events": {"SessionStart": "session_start", "UserPromptSubmit": "turn", "PostToolUse": "tool"},
        # Codex CLI 0.179.0 treats stdout starting with "[" as JSON on
        # SessionStart and UserPromptSubmit. PostToolUse also requires JSON context.
        # See https://github.com/openai/codex/tree/rust-v0.179.0/codex-rs/hooks/src
        "json_context_events": {"SessionStart", "UserPromptSubmit", "PostToolUse"},
    },
    "antigravity": {
        "source": "https://antigravity.google/docs/build-plugins/ (hook commands run with the "
        "plugin root as cwd and should use relative paths) and a live probe on Antigravity "
        "CLI 1.5.30, 2026-12-19: cwd and PLUGIN_ROOT were ~/.gemini/config/plugins/<name>, "
        "PLUGIN_DATA was set, and invocationNum was 0 at each user turn and counted up per "
        "model call within it. SessionStart is not hooked: it fires in the same second as "
        "the first PreInvocation, which already stamps the turn.",
        "plugin": ROOT / "plugins" / "antigravity",
        "hooks_file": ROOT / "plugins" / "antigravity" / "hooks.json",
        "env": {"PLUGIN_ROOT": "plugin", "PLUGIN_DATA": "data"},
        "cwd": "plugin",
        "events": {"PreInvocation": "turn"},
        "json_context_events": set(),
    },
}

# The exact keyword arguments Hermes passes to pre_llm_call hooks
# (hermes-agent agent/turn_context.py:988-999, checked at 364f6582).
HERMES_PRE_LLM_CALL_KWARGS = {
    "session_id": "hermes-session",
    "task_id": "hermes-task",
    "turn_id": "hermes-turn-1",
    "user_message": "let's pick this up tomorrow",
    "conversation_history": [],
    "is_first_turn": True,
    "model": "test-model",
    "platform": "cli",
    "parent_session_id": "",
    "sender_id": "",
}


def _payload(agent: str, hook_event: str, workspace: str) -> dict:
    if agent == "antigravity":
        # The keys a PreInvocation payload carried in the live probe.
        return {
            "artifactDirectoryPath": workspace,
            "conversationId": "contract-ag",
            "cwd": workspace,
            "hookEventName": hook_event,
            "initialNumSteps": 1,
            "invocationNum": 0,
            "lastUserInput": "let's pick this up tomorrow",
            "modelName": "test-model",
            "rootConversationId": "contract-ag",
            "transcriptPath": workspace + "/transcript.jsonl",
            "workspacePaths": [workspace],
        }
    return {"session_id": f"contract-{agent}", "cwd": workspace, "hook_event_name": hook_event}


def _commands(hooks_file: Path) -> list[tuple[str, str]]:
    """(event, command) pairs from a Claude/Codex nested or Antigravity flat hooks file."""
    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    events = data["hooks"] if "hooks" in data else next(iter(data.values()))
    pairs: list[tuple[str, str]] = []
    for event, entries in events.items():
        for entry in entries:
            for hook in entry.get("hooks", [entry]):
                pairs.append((event, hook["command"]))
    return pairs


@unittest.skipIf(sys.platform == "win32", "hook commands are POSIX shell strings")
class TestHarnessHookContracts(unittest.TestCase):
    def test_every_hook_command_runs_under_its_harness(self) -> None:
        for agent, spec in HARNESSES.items():
            pairs = _commands(spec["hooks_file"])
            self.assertEqual(
                {event for event, _ in pairs},
                set(spec["events"]),
                msg=f"{spec['hooks_file'].relative_to(ROOT)} must hook exactly the events "
                f"{agent} emits, per HARNESSES in tests/test_harness_contracts.py",
            )
            for event, command in pairs:
                with self.subTest(agent=agent, event=event), tempfile.TemporaryDirectory() as tmp:
                    workspace = Path(tmp) / "workspace"
                    data = Path(tmp) / "plugin-data"
                    workspace.mkdir()
                    data.mkdir()
                    places = {"plugin": str(spec["plugin"]), "data": str(data), "workspace": str(workspace)}
                    # Start from a bare environment so a variable set by the shell running
                    # these tests (e.g. CLAUDE_PLUGIN_ROOT inside Claude Code) can't mask a bug.
                    env = {
                        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                        "HOME": tmp,
                        "AI_TIMESENSE_STATE_DIR": str(Path(tmp) / "state"),
                    }
                    env.update({var: places[target] for var, target in spec["env"].items()})
                    proc = subprocess.run(
                        ["/bin/sh", "-c", command],
                        input=json.dumps(_payload(agent, event, str(workspace))),
                        text=True,
                        capture_output=True,
                        cwd=places[spec["cwd"]],
                        env=env,
                        timeout=30,
                    )
                    self.assertEqual(
                        proc.returncode,
                        0,
                        msg=f"{agent} {event} hook failed under the {agent} contract "
                        f"({spec['source']}).\ncommand: {command}\nstderr: {proc.stderr}",
                    )
                    self.assertTrue(
                        proc.stdout.strip(),
                        msg=f"{agent} {event} hook printed nothing on a fresh session; "
                        f"it should emit a time anchor.\ncommand: {command}",
                    )
                    if event in spec["json_context_events"]:
                        out = json.loads(proc.stdout)["hookSpecificOutput"]
                        self.assertEqual(out["hookEventName"], event, msg=f"{agent} {event} must name its own event")
                        self.assertTrue(out["additionalContext"].startswith("[timesense:"))


if __name__ == "__main__":
    unittest.main()
