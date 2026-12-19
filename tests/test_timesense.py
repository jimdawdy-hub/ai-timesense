#!/usr/bin/env python3
"""Unit, concurrency, installer, manifest, and adapter tests for ai-timesense."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import install as installer  # noqa: E402
import timesense  # noqa: E402
from test_harness_contracts import HERMES_PRE_LLM_CALL_KWARGS  # noqa: E402

CST = dt.timezone(dt.timedelta(hours=-6), name="CST")
UTC = dt.timezone.utc


def _ts(y: int, mo: int, d: int, h: int, mi: int = 0, tz: dt.tzinfo = CST) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, tzinfo=tz)


class TestTimesenseCore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_session_start_and_rapid_turn_suppression(self) -> None:
        msg1 = timesense.evaluate(
            event="session_start",
            agent="claude",
            session_id="s1",
            now=_ts(2026, 12, 19, 14, 0),
            state_dir=self.state_dir,
        )
        self.assertIsNotNone(msg1)
        self.assertIn("Sat 2026-12-19 14:00 CST (afternoon)", msg1)
        self.assertIn("new session", msg1)

        # First turn 1 minute later: suppressed (0 tokens).
        msg2 = timesense.evaluate(
            event="turn",
            agent="claude",
            session_id="s1",
            now=_ts(2026, 12, 19, 14, 1),
            state_dir=self.state_dir,
        )
        self.assertIsNone(msg2)

        # Rapid follow-up 2 minutes later: still suppressed.
        msg3 = timesense.evaluate(
            event="turn",
            agent="claude",
            session_id="s1",
            now=_ts(2026, 12, 19, 14, 3),
            state_dir=self.state_dir,
        )
        self.assertIsNone(msg3)

    def test_resumed_session_start_does_not_duplicate_rollover(self) -> None:
        # CR-05 regression: resumed SessionStart anchors date/period so immediate turn is silent.
        timesense.evaluate(event="turn", agent="claude", session_id="res1", now=_ts(2026, 12, 19, 23, 15), state_dir=self.state_dir)
        resume_msg = timesense.evaluate(
            event="session_start",
            agent="claude",
            session_id="res1",
            now=_ts(2026, 12, 20, 8, 12),
            state_dir=self.state_dir,
        )
        self.assertIsNotNone(resume_msg)
        self.assertIn("resumed session", resume_msg)
        self.assertIn("+8h57m", resume_msg)

        # 10 seconds later, user submits prompt -> must NOT emit duplicate NEW DAY banner.
        first_prompt = timesense.evaluate(
            event="turn",
            agent="claude",
            session_id="res1",
            now=_ts(2026, 12, 20, 8, 12) + dt.timedelta(seconds=10),
            state_dir=self.state_dir,
        )
        self.assertIsNone(first_prompt)

    def test_sustained_rapid_turns_reanchor_every_30m(self) -> None:
        # WR-02 regression: turns every 4 minutes must re-anchor after 30m.
        t0 = _ts(2026, 12, 19, 12, 0)
        timesense.evaluate(event="session_start", agent="claude", session_id="burst1", now=t0, state_dir=self.state_dir)
        emitted = []
        for step in range(1, 10):  # 4m, 8m, ..., 36m
            msg = timesense.evaluate(
                event="turn",
                agent="claude",
                session_id="burst1",
                now=t0 + dt.timedelta(minutes=step * 4),
                state_dir=self.state_dir,
            )
            if msg is not None:
                emitted.append((step * 4, msg))
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0], 32)
        self.assertIn("active 32m since last tag", emitted[0][1])

    def test_short_gap_compact_delta(self) -> None:
        timesense.evaluate(event="turn", agent="claude", session_id="s2", now=_ts(2026, 12, 19, 14, 0), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="s2", now=_ts(2026, 12, 19, 14, 23), state_dir=self.state_dir)
        self.assertEqual(msg, "[timesense: +23m · 14:23 CST]")

    def test_same_period_long_gap_no_duplicate_period_and_origin_label(self) -> None:
        # WR-08 regression: delayed first turn says "session start" and doesn't repeat "(afternoon)".
        timesense.evaluate(event="session_start", agent="claude", session_id="s2b", now=_ts(2026, 12, 19, 12, 10), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="s2b", now=_ts(2026, 12, 19, 14, 30), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("since session start", msg)
        self.assertNotIn("since session start (afternoon)", msg)

    def test_period_shift_within_same_day(self) -> None:
        timesense.evaluate(event="turn", agent="codex", session_id="s3", now=_ts(2026, 12, 19, 16, 55), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="codex", session_id="s3", now=_ts(2026, 12, 19, 17, 5), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("(evening)", msg)
        self.assertIn("+10m since last msg (afternoon)", msg)

    def test_overnight_rollover(self) -> None:
        timesense.evaluate(event="turn", agent="claude", session_id="s4", now=_ts(2026, 12, 19, 23, 15), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="s4", now=_ts(2026, 12, 20, 8, 12), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("Sun 2026-12-20 08:12 CST (morning)", msg)
        self.assertIn("NEW DAY (tomorrow from last msg: Sat 23:15 night, +8h57m)", msg)

    def test_multi_day_gap(self) -> None:
        timesense.evaluate(event="turn", agent="claude", session_id="s5", now=_ts(2026, 12, 19, 22, 0), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="s5", now=_ts(2026, 12, 22, 9, 30), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("Tue 2026-12-22 09:30 CST (morning)", msg)
        self.assertIn("+2d11h", msg)
        self.assertIn("Sat Dec 19, night", msg)

    def test_cadence_excludes_break_gap_from_prev_median(self) -> None:
        # WR-01 regression: non-uniform prior gaps [2m, 4m, 5m, 50m, 55m] have median 5m.
        t = _ts(2026, 12, 19, 10, 0)
        timesense.evaluate(event="turn", agent="claude", session_id="cad1", now=t, state_dir=self.state_dir)
        for mins in (2, 4, 5, 50, 55):
            t += dt.timedelta(minutes=mins)
            timesense.evaluate(event="turn", agent="claude", session_id="cad1", now=t, state_dir=self.state_dir)
        # Now take an 8h break: prev cadence must still be ~5m, NOT skewed by the 8h break!
        t += dt.timedelta(hours=8)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="cad1", now=t, state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("resumed from pause (prev cadence ~5m)", msg)

    def test_cross_timezone_and_same_day_backward_clock_shift(self) -> None:
        # WR-03 regression: 10 minutes elapsed across CST -> UTC is NOT a new day!
        timesense.evaluate(event="turn", agent="claude", session_id="tz1", now=_ts(2026, 12, 19, 23, 55, CST), state_dir=self.state_dir)
        msg = timesense.evaluate(event="turn", agent="claude", session_id="tz1", now=_ts(2026, 12, 20, 6, 5, UTC), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertNotIn("NEW DAY", msg)
        self.assertIn("+10m", msg)

        # Same-day backward clock jump (-2h) must emit clock shift detected.
        timesense.evaluate(event="turn", agent="claude", session_id="bw1", now=_ts(2026, 12, 19, 15, 0), state_dir=self.state_dir)
        msg_bw = timesense.evaluate(event="turn", agent="claude", session_id="bw1", now=_ts(2026, 12, 19, 13, 0), state_dir=self.state_dir)
        self.assertIsNotNone(msg_bw)
        self.assertIn("clock shift detected", msg_bw)

    def test_ephemeral_mode_retains_anchor_and_cadence(self) -> None:
        t0 = _ts(2026, 12, 19, 14, 0)
        msg = None
        for i in range(6):
            msg = timesense.evaluate(
                event="turn",
                agent="hermes",
                session_id="h1",
                ephemeral=True,
                now=t0 + dt.timedelta(minutes=i),
                state_dir=self.state_dir,
            )
            self.assertIsNotNone(msg)
        assert msg is not None
        self.assertIn("active burst", msg)
        self.assertIn("turn 6", msg)

        msg_next = timesense.evaluate(
            event="turn",
            agent="hermes",
            session_id="h1",
            ephemeral=True,
            now=_ts(2026, 12, 20, 8, 5),
            state_dir=self.state_dir,
        )
        assert msg_next is not None
        self.assertIn("NEW DAY", msg_next)
        self.assertIn("session", msg_next)
        self.assertIn("resumed from pause", msg_next)

    def test_subagent_does_not_pollute_global_counters(self) -> None:
        # WR-06 regression
        timesense.evaluate(event="session_start", agent="claude", session_id="main1", now=_ts(2026, 12, 19, 9, 0), state_dir=self.state_dir)
        for i in range(5):
            timesense.evaluate(
                event="session_start",
                agent="claude",
                session_id=f"sub{i}",
                is_subagent=True,
                now=_ts(2026, 12, 19, 9, 5 + i),
                state_dir=self.state_dir,
            )
        msg2 = timesense.evaluate(event="session_start", agent="claude", session_id="main2", now=_ts(2026, 12, 19, 11, 0), state_dir=self.state_dir)
        self.assertIn("2nd session today", msg2)
        self.assertIn("last active 2h ago", msg2)

    def test_corrupt_state_and_bad_field_types_fail_open(self) -> None:
        # WR-04 regression
        p = self.state_dir / "state.json"
        p.write_text('{"sessions": [], "global": null}', encoding="utf-8")
        msg = timesense.evaluate(event="session_start", agent="claude", session_id="c1", now=_ts(2026, 12, 19, 14, 0), state_dir=self.state_dir)
        self.assertIsNotNone(msg)
        self.assertIn("new session", msg)

        p.write_text("{not valid json", encoding="utf-8")
        msg2 = timesense.evaluate(event="session_start", agent="claude", session_id="c2", now=_ts(2026, 12, 19, 14, 5), state_dir=self.state_dir)
        self.assertIsNotNone(msg2)
        self.assertIn("new session", msg2)

    def test_status_agent_filter_and_reset_scoping(self) -> None:
        # WR-07 regression
        timesense.evaluate(event="session_start", agent="claude", session_id="shared", now=_ts(2026, 12, 19, 14, 0), state_dir=self.state_dir)
        timesense.evaluate(event="turn", agent="codex", session_id="shared", now=_ts(2026, 12, 19, 14, 1), state_dir=self.state_dir)

        info_codex = timesense.status_summary("shared", "codex", state_dir=self.state_dir)
        self.assertEqual(info_codex["active_session"]["key"], "codex:shared")

        timesense.reset_state("shared", agent="claude", state_dir=self.state_dir)
        info_after = timesense.status_summary("shared", "codex", state_dir=self.state_dir)
        self.assertEqual(info_after["tracked_sessions"], 1)
        self.assertEqual(info_after["active_session"]["key"], "codex:shared")

    def test_concurrent_evaluate_preserves_all_sessions(self) -> None:
        # CR-04 regression: parallel threads writing distinct sessions must lose zero records.
        def _worker(idx: int) -> None:
            timesense.evaluate(
                event="turn",
                agent="claude",
                session_id=f"conc-{idx}",
                now=_ts(2026, 12, 19, 14, 0) + dt.timedelta(seconds=idx),
                state_dir=self.state_dir,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_worker, range(24)))

        info = timesense.status_summary(state_dir=self.state_dir)
        self.assertEqual(info["tracked_sessions"], 24)

    def test_state_is_written_only_under_the_lock(self) -> None:
        # CR-04 regression: a write outside _state_lock loses concurrent sessions.
        src = (ROOT / "core" / "timesense.py").read_text(encoding="utf-8")
        calls = [ln.strip() for ln in src.splitlines() if "_write_state(" in ln and not ln.lstrip().startswith("def ")]
        self.assertEqual(
            calls,
            ["_write_state(self.path, state)"],
            msg="core/timesense.py: write state only with `with _state_lock(path) as st: ... st.save(state)`; "
            "_write_state is called from _LockedState.save alone",
        )

    def test_plugin_data_does_not_override_writable_default_state_dir(self) -> None:
        # CR-07 regression
        old_explicit = os.environ.pop("AI_TIMESENSE_STATE_DIR", None)
        old_xdg = os.environ.pop("XDG_STATE_HOME", None)
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = str(self.state_dir / "plugin-data")
        try:
            resolved = timesense.default_state_dir()
            self.assertEqual(resolved, Path.home() / ".local" / "state" / "ai-timesense")
        finally:
            if old_explicit is not None:
                os.environ["AI_TIMESENSE_STATE_DIR"] = old_explicit
            if old_xdg is not None:
                os.environ["XDG_STATE_HOME"] = old_xdg
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


class TestAdaptersAndInstaller(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ)
        self.env["AI_TIMESENSE_STATE_DIR"] = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_hook(self, script: Path, agent: str, event: str, payload: dict) -> str:
        proc = subprocess.run(
            [sys.executable, str(script), "hook", "--agent", agent, "--event", event],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=self.env,
            check=True,
        )
        return proc.stdout.strip()

    def test_claude_and_codex_plain_stdout(self) -> None:
        for agent, script in (
            ("claude", ROOT / "plugins" / "claude" / "scripts" / "timesense.py"),
            ("codex", ROOT / "plugins" / "codex" / "scripts" / "timesense.py"),
        ):
            out = self._run_hook(script, agent, "session_start", {"session_id": f"{agent}1", "cwd": "/tmp"})
            self.assertTrue(out.startswith("[timesense:"))
            out2 = self._run_hook(script, agent, "turn", {"session_id": f"{agent}1", "cwd": "/tmp"})
            self.assertEqual(out2, "")

    def test_antigravity_invocation_gating_and_schema(self) -> None:
        script = ROOT / "plugins" / "antigravity" / "scripts" / "timesense.py"
        # Even without hookEventName, invocationNum != 0 with --event turn must skip.
        out_skip = self._run_hook(script, "antigravity", "turn", {"conversationId": "ag1", "invocationNum": 2})
        self.assertEqual(json.loads(out_skip), {})

        out = self._run_hook(
            script,
            "antigravity",
            "turn",
            {"conversationId": "ag1", "hookEventName": "PreInvocation", "invocationNum": 0, "workspacePaths": ["/tmp/ws"]},
        )
        data = json.loads(out)
        self.assertIn("injectSteps", data)
        self.assertIn("systemMessage", data["injectSteps"][0]["systemMessage"])

    def test_hermes_real_package_loader_and_adaptive_mode(self) -> None:
        # WR-11 + CR-03 regression: load plugin the exact way Hermes plugins_loader.py does.
        plugin_dir = ROOT / "plugins" / "hermes" / "ai-timesense"
        init_file = plugin_dir / "__init__.py"
        ns_name = "hermes_plugins_test"
        mod_name = f"{ns_name}.ai_timesense"
        ns_pkg = types.ModuleType(ns_name)
        ns_pkg.__path__ = []
        ns_pkg.__package__ = ns_name
        sys.modules[ns_name] = ns_pkg

        old_dont_write = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            mod_name, init_file, submodule_search_locations=[str(plugin_dir)]
        )
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        mod.__package__ = mod_name
        mod.__path__ = [str(plugin_dir)]
        sys.modules[mod_name] = mod

        old_state_env = os.environ.get("AI_TIMESENSE_STATE_DIR")
        os.environ["AI_TIMESENSE_STATE_DIR"] = self.tmp.name
        try:
            spec.loader.exec_module(mod)
            registered = {}
            skills = {}

            class FakeCtx:
                def register_hook(self, name, fn):
                    registered[name] = fn

                def register_skill(self, name, path):
                    skills[name] = path

            mod.register(FakeCtx())
            self.assertIn("pre_llm_call", registered)
            self.assertIn("ai-timesense", skills)

            # Call with exactly the kwargs Hermes passes. A second Hermes session must get
            # its own anchor; an adapter keyed on a kwarg Hermes never sends would merge them.
            hook = registered["pre_llm_call"]
            res1 = hook(**HERMES_PRE_LLM_CALL_KWARGS)
            self.assertIsInstance(res1, dict)
            self.assertTrue(res1["context"].startswith("[timesense:"))
            other = dict(HERMES_PRE_LLM_CALL_KWARGS, session_id="hermes-other", task_id="other-task")
            self.assertIsNotNone(hook(**other), msg="a new Hermes session_id must start a new session")
            # Immediate next turn in the first session is silent (persisted mode).
            again = dict(HERMES_PRE_LLM_CALL_KWARGS, turn_id="hermes-turn-2", is_first_turn=False)
            self.assertIsNone(hook(**again))
        finally:
            sys.dont_write_bytecode = old_dont_write
            if old_state_env is None:
                os.environ.pop("AI_TIMESENSE_STATE_DIR", None)
            else:
                os.environ["AI_TIMESENSE_STATE_DIR"] = old_state_env
            for k in list(sys.modules):
                if k == mod_name or k.startswith(f"{mod_name}.") or k == ns_name:
                    sys.modules.pop(k, None)

    def test_installer_idempotent_preserves_siblings_and_uninstalls_cleanly(self) -> None:
        # CR-06 regression
        cfg = Path(self.tmp.name) / "settings.json"
        skill_dst = Path(self.tmp.name) / "skills" / "ai-timesense" / "SKILL.md"
        cfg.write_text(json.dumps({
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": "node /other/tdd.cjs"}]}
                ]
            }
        }), encoding="utf-8")

        # Install twice -> must not duplicate.
        installer.install_hook_json(cfg, "claude", False, False, skill_dst=skill_dst)
        installer.install_hook_json(cfg, "claude", False, False, skill_dst=skill_dst)
        data = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 2)
        self.assertEqual(len(data["hooks"]["SessionStart"]), 1)
        self.assertTrue(skill_dst.exists())

        # Uninstall -> removes only timesense hooks, preserves sibling tdd hook.
        installer.install_hook_json(cfg, "claude", True, False, skill_dst=skill_dst)
        data2 = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(data2["hooks"]["UserPromptSubmit"]), 1)
        self.assertNotIn("SessionStart", data2["hooks"])
        self.assertFalse(skill_dst.exists())

        # Uninstall on missing file -> must NOT create the file.
        missing = Path(self.tmp.name) / "missing.json"
        installer.install_hook_json(missing, "codex", True, False)
        self.assertFalse(missing.exists())

    def test_manifests_and_sync_parity(self) -> None:
        # CR-01 schema checks
        codex_mkt = json.loads((ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertIsInstance(codex_mkt["plugins"][0]["source"], dict)
        self.assertEqual(codex_mkt["plugins"][0]["source"]["source"], "local")

        codex_plugin = json.loads((ROOT / "plugins" / "codex" / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(codex_plugin["hooks"], "./hooks/hooks.json")
        self.assertEqual(codex_plugin["skills"], "./skills/")

        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sync.py"), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
