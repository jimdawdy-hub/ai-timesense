#!/usr/bin/env python3
"""Core, adapter, installer and manifest tests for ai-timesense."""

from __future__ import annotations

import concurrent.futures
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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

    def _say(self, event: str, when: dt.datetime, session: str = "s1") -> str:
        return timesense.evaluate(event=event, agent="claude", session_id=session, now=when, state_dir=self.state_dir)

    def test_every_turn_is_stamped_and_short_gaps_add_nothing(self) -> None:
        self.assertEqual(
            self._say("session_start", _ts(2026, 12, 19, 21, 30)),
            "[timesense: Sat 2026-12-19 21:30 CST · new session · born 2026-12-19]",
        )
        self.assertEqual(self._say("turn", _ts(2026, 12, 19, 21, 31)), "[timesense: Sat 2026-12-19 21:31 CST]")
        # 54 minutes on the same day is below the gap threshold.
        self.assertEqual(self._say("turn", _ts(2026, 12, 19, 22, 25)), "[timesense: Sat 2026-12-19 22:25 CST]")

    def test_exactly_one_hour_adds_elapsed_time(self) -> None:
        self._say("turn", _ts(2026, 12, 19, 14, 10))
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 19, 15, 10)),
            "[timesense: Sat 2026-12-19 15:10 CST · 1h since last message]",
        )

    def test_gap_of_an_hour_or_more_names_the_last_message(self) -> None:
        self._say("turn", _ts(2026, 12, 19, 14, 10))
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 19, 16, 25)),
            "[timesense: Sat 2026-12-19 16:25 CST · 2h15m since last message]",
        )

    def test_overnight_shows_new_day_and_elapsed_time(self) -> None:
        # The case the plugin exists for: "let's do that tomorrow" said last night.
        self._say("turn", _ts(2026, 12, 19, 23, 10))
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 20, 8, 15)),
            "[timesense: Sun 2026-12-20 08:15 CST · new day · "
            "9h5m since last message · born 2026-12-19]",
        )

    def test_day_change_after_a_short_gap_still_says_new_day(self) -> None:
        self._say("turn", _ts(2026, 12, 19, 23, 50))
        self.assertIn(
            "new day · 20m since last message",
            self._say("turn", _ts(2026, 12, 20, 0, 10)),
        )

    def test_multi_day_gap(self) -> None:
        self._say("turn", _ts(2026, 12, 20, 8, 50))
        self.assertIn(
            "new day · 2d since last message",
            self._say("turn", _ts(2026, 12, 22, 8, 50)),
        )

    def test_resumed_session_reports_the_gap_once(self) -> None:
        # CR-05 regression: the first prompt after a resumed SessionStart must not repeat the gap.
        self._say("turn", _ts(2026, 12, 19, 23, 15))
        self.assertIn("new day", self._say("session_start", _ts(2026, 12, 20, 8, 12)))
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 20, 8, 12) + dt.timedelta(seconds=10)),
            "[timesense: Sun 2026-12-20 08:12 CST]",
        )

    def test_delayed_first_message_is_measured_from_session_start(self) -> None:
        # WR-08 regression: no "last message" before the user has sent one.
        self._say("session_start", _ts(2026, 12, 19, 9, 0))
        self.assertIn("2h since the session started", self._say("turn", _ts(2026, 12, 19, 11, 0)))

    def test_timezone_change_compares_local_calendar_days(self) -> None:
        # WR-03 regression: 23:30 CST is 21:30 PST the same day, 30 minutes before 22:00 PST.
        pst = dt.timezone(dt.timedelta(hours=-8), name="PST")
        self._say("turn", _ts(2026, 12, 19, 23, 30))
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 19, 22, 0, tz=pst)),
            "[timesense: Sat 2026-12-19 22:00 PST]",
        )

    def test_parallel_sessions_keep_separate_clocks(self) -> None:
        # CR-04/WR-06 regression: one file per session, so parallel sessions can't clobber each other.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            outs = list(pool.map(lambda i: self._say("turn", _ts(2026, 12, 19, 14, 0), session=f"conc-{i}"), range(24)))
        self.assertTrue(all(o.endswith("· new session · born 2026-12-19]") for o in outs))
        self.assertEqual(len(list((self.state_dir / "sessions").glob("*.json"))), 24)
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 19, 14, 5), session="conc-7"),
            "[timesense: Sat 2026-12-19 14:05 CST]",
        )

    def test_corrupt_state_starts_a_new_session(self) -> None:
        path = timesense._session_file(self.state_dir, "claude", "s1", None)
        path.parent.mkdir(parents=True)
        for junk in ('{"last": 5, "event": []}', "not json", "[]"):
            path.write_text(junk, encoding="utf-8")
            self.assertIn("new session", self._say("turn", _ts(2026, 12, 19, 14, 0)))

    def test_idle_sessions_are_forgotten_at_session_start(self) -> None:
        now = _ts(2026, 12, 19, 14, 0)
        self._say("turn", now, session="old")
        old = timesense._session_file(self.state_dir, "claude", "old", None)
        stale = now.timestamp() - (timesense.FORGET_DAYS + 1) * 86400
        os.utime(old, (stale, stale))
        self._say("session_start", now, session="new")
        self.assertFalse(old.exists())
        self.assertTrue(timesense._session_file(self.state_dir, "claude", "new", None).exists())

    def test_tool_events_restamp_after_ten_minutes_of_work(self) -> None:
        self._say("turn", _ts(2026, 12, 19, 10, 0))
        self.assertEqual(self._say("tool", _ts(2026, 12, 19, 10, 5)), "")
        self.assertEqual(
            self._say("tool", _ts(2026, 12, 19, 10, 11)),
            "[timesense: Sat 2026-12-19 10:11 CST · 11m since last message]",
        )
        self.assertEqual(self._say("tool", _ts(2026, 12, 19, 10, 15)), "", msg="at most one stamp per ten minutes")
        self.assertIn("22m since last message", self._say("tool", _ts(2026, 12, 19, 10, 22)))
        # Tool stamps don't count as messages: the next turn's gap still runs from 10:00.
        self.assertIn("1h5m since last message", self._say("turn", _ts(2026, 12, 19, 11, 5)))

    def test_long_work_past_midnight_reports_elapsed_time(self) -> None:
        self._say("turn", _ts(2026, 12, 19, 23, 55))
        self.assertEqual(
            self._say("tool", _ts(2026, 12, 20, 0, 15)),
            "[timesense: Sun 2026-12-20 00:15 CST · 20m since last message]",
        )

    def test_compact_session_turn_and_next_day(self) -> None:
        self._say("session_start", _ts(2026, 12, 19, 21, 30), session="first")
        self.assertEqual(
            self._say("session_start", _ts(2026, 12, 22, 23, 9)),
            "[timesense: Tue 2026-12-22 23:09 CST · new session · born 2026-12-19]",
        )
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 22, 23, 12)),
            "[timesense: Tue 2026-12-22 23:12 CST]",
        )
        self.assertEqual(
            self._say("turn", _ts(2026, 12, 23, 8, 20)),
            "[timesense: Wed 2026-12-23 08:20 CST · new day · 9h8m since last message · born 2026-12-19]",
        )

    def test_age_is_still_available_on_demand(self) -> None:
        born = dt.date(2026, 12, 19)
        self.assertEqual(timesense._age_span(born, dt.date(2027, 12, 19)), "1y")
        self.assertEqual(timesense._age_span(born, dt.date(2028, 1, 22)), "1y 34d")
        self.assertEqual(timesense._age_span(born, dt.date(2036, 12, 20)), "10y 1d")

    def test_birthday_comes_with_a_new_day_not_every_turn(self) -> None:
        self._say("session_start", _ts(2026, 12, 19, 21, 30))
        self.assertNotIn("· born", self._say("turn", _ts(2026, 12, 19, 23, 0)))
        self.assertNotIn("· born", self._say("tool", _ts(2026, 12, 19, 23, 30)))
        self.assertIn("born 2026-12-19", self._say("turn", _ts(2026, 12, 20, 0, 5)))

    def test_birthday_outlives_idle_session_cleanup(self) -> None:
        self._say("session_start", _ts(2026, 12, 19, 21, 30))
        life = timesense._life_file(self.state_dir, "claude")
        ancient = _ts(2016, 1, 1, 0, 0).timestamp()
        os.utime(life, (ancient, ancient))
        self.assertIn("born 2026-12-19", self._say("session_start", _ts(2030, 1, 1, 9, 0), session="later"))
        self.assertTrue(life.exists())

    def test_unreadable_birthday_is_never_overwritten(self) -> None:
        life = timesense._life_file(self.state_dir, "claude")
        life.parent.mkdir(parents=True)
        life.write_text("hand-edited by mistake", encoding="utf-8")
        out = self._say("session_start", _ts(2026, 12, 19, 21, 30))
        self.assertNotIn("born", out)
        self.assertEqual(life.read_text(encoding="utf-8"), "hand-edited by mistake")

    def test_each_agent_name_has_its_own_birthday(self) -> None:
        self._say("session_start", _ts(2026, 12, 19, 9, 0))
        later = _ts(2026, 12, 25, 9, 0)
        codex = timesense.evaluate("session_start", agent="codex", session_id="c1", now=later, state_dir=self.state_dir)
        self.assertIn("born 2026-12-25", codex)
        with mock.patch.dict(os.environ, {"AI_TIMESENSE_NAME": "herbie"}):
            self.assertIn("born 2026-12-25", timesense.evaluate("session_start", agent="hermes", session_id="h1", now=later, state_dir=self.state_dir))
        self.assertIn("born 2026-12-19", self._say("session_start", later, session="s2"))

    def test_birthday_command_sets_and_shows_the_birthday(self) -> None:
        shown, errors = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"AI_TIMESENSE_STATE_DIR": str(self.state_dir)}), \
                contextlib.redirect_stdout(shown), contextlib.redirect_stderr(errors):
            self.assertEqual(timesense.main(["birthday", "claude", "--set", "2025-06-01T12:00-06:00"]), 0)
            self.assertEqual(timesense.main(["birthday", "claude", "--set", "June 1st"]), 2)
        self.assertIn("claude: born Sun 2025-06-01", shown.getvalue())
        self.assertIn(", age ", shown.getvalue())
        self.assertIn("not a date", errors.getvalue())
        self.assertIn("born 2025-06-01", self._say("session_start", _ts(2026, 12, 19, 21, 30)))

    def test_user_time_zone_setting(self) -> None:
        utc_evening = _ts(2026, 12, 20, 2, 0, tz=UTC)
        with mock.patch.dict(os.environ, {"AI_TIMESENSE_TZ": "America/Chicago"}):
            self.assertEqual(
                self._say("turn", utc_evening),
                "[timesense: Sat 2026-12-19 20:00 CST · new session · born 2026-12-19]",
            )
        with mock.patch.dict(os.environ, {"AI_TIMESENSE_TZ": "Mars/Olympus_Mons"}):
            out = self._say("turn", utc_evening, session="s2")
        self.assertTrue(out.startswith("[timesense: Sun 2026-12-20 02:00 UTC · new session · born 2026-12-20"))
        self.assertIn("unknown AI_TIMESENSE_TZ 'Mars/Olympus_Mons'", out)

    def test_idle_sessions_are_forgotten_when_a_new_session_starts_without_session_start(self) -> None:
        # Hermes and Antigravity never send session_start; their new sessions must still clean up.
        now = _ts(2026, 12, 19, 14, 0)
        self._say("turn", now, session="old")
        old = timesense._session_file(self.state_dir, "claude", "old", None)
        stale = now.timestamp() - (timesense.FORGET_DAYS + 1) * 86400
        os.utime(old, (stale, stale))
        self._say("turn", now, session="fresh")
        self.assertFalse(old.exists())

    def test_plugin_data_does_not_override_writable_default_state_dir(self) -> None:
        # CR-07 requires a writable home even when the runner's real home is read-only.
        env = {"HOME": str(self.state_dir), "PLUGIN_DATA": str(self.state_dir / "plugin-data")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(timesense.default_state_dir(), self.state_dir / ".local" / "state" / "ai-timesense")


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

    def _seed_turn(self, agent: str, session: str, minutes_ago: int) -> None:
        then = dt.datetime.now().astimezone() - dt.timedelta(minutes=minutes_ago)
        timesense.evaluate("turn", agent=agent, session_id=session, now=then, state_dir=Path(self.tmp.name))

    def test_claude_and_codex_outputs(self) -> None:
        for agent, script in (
            ("claude", ROOT / "plugins" / "claude" / "scripts" / "timesense.py"),
            ("codex", ROOT / "plugins" / "codex" / "scripts" / "timesense.py"),
        ):
            out = self._run_hook(script, agent, "session_start", {"session_id": f"{agent}1", "cwd": "/tmp"})
            out2 = self._run_hook(script, agent, "turn", {"session_id": f"{agent}1", "cwd": "/tmp"})
            if agent == "codex":
                out = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                out2 = json.loads(out2)["hookSpecificOutput"]["additionalContext"]
            self.assertTrue(out.startswith("[timesense:"))
            self.assertTrue(out2.startswith("[timesense:"))
            self.assertNotIn("new session", out2)
            self.assertEqual(self._run_hook(script, agent, "tool", {"session_id": f"{agent}1", "cwd": "/tmp"}), "")
            self._seed_turn(agent, f"{agent}2", minutes_ago=15)
            late = json.loads(self._run_hook(script, agent, "tool", {"session_id": f"{agent}2", "cwd": "/tmp/sub"}))
            self.assertEqual(late["hookSpecificOutput"]["hookEventName"], "PostToolUse")
            self.assertIn("15m since last message", late["hookSpecificOutput"]["additionalContext"])

    def test_antigravity_invocation_gating_and_schema(self) -> None:
        script = ROOT / "plugins" / "antigravity" / "scripts" / "timesense.py"
        out = self._run_hook(
            script,
            "antigravity",
            "turn",
            {"conversationId": "ag1", "hookEventName": "PreInvocation", "invocationNum": 0, "workspacePaths": ["/tmp/ws"]},
        )
        data = json.loads(out)
        self.assertIn("injectSteps", data)
        self.assertIn("systemMessage", data["injectSteps"][0]["systemMessage"])
        # Later model calls in the same turn are mid-task: silent until ten minutes of work.
        out_skip = self._run_hook(script, "antigravity", "turn", {"conversationId": "ag1", "invocationNum": 2})
        self.assertEqual(json.loads(out_skip), {})
        self._seed_turn("antigravity", "ag2", minutes_ago=15)
        late = json.loads(self._run_hook(script, "antigravity", "turn", {"conversationId": "ag2", "invocationNum": 3}))
        self.assertIn("15m since last message", late["injectSteps"][0]["systemMessage"]["systemMessage"])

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
            self.assertIn("new session", hook(**HERMES_PRE_LLM_CALL_KWARGS)["context"])
            other = dict(HERMES_PRE_LLM_CALL_KWARGS, session_id="hermes-other", task_id="other-task")
            self.assertIn("new session", hook(**other)["context"], msg="a new Hermes session_id must start a new session")
            # The next turn in the first session is stamped as a continuation.
            again = dict(HERMES_PRE_LLM_CALL_KWARGS, turn_id="hermes-turn-2", is_first_turn=False)
            res = hook(**again)["context"]
            self.assertTrue(res.startswith("[timesense:"))
            self.assertNotIn("new session", res)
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
        # A quick install hooks exactly what the marketplace plugin hooks.
        plugin_events = set(json.loads((ROOT / "plugins" / "claude" / "hooks" / "hooks.json").read_text())["hooks"])
        self.assertEqual(set(data["hooks"]), plugin_events)
        self.assertIn("--event tool", data["hooks"]["PostToolUse"][0]["hooks"][0]["command"])

        # Uninstall -> removes only timesense hooks, preserves sibling tdd hook.
        installer.install_hook_json(cfg, "claude", True, False, skill_dst=skill_dst)
        data2 = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(data2["hooks"]["UserPromptSubmit"]), 1)
        self.assertNotIn("SessionStart", data2["hooks"])
        self.assertNotIn("PostToolUse", data2["hooks"])
        self.assertFalse(skill_dst.exists())

        # Uninstall on missing file -> must NOT create the file.
        missing = Path(self.tmp.name) / "missing.json"
        installer.install_hook_json(missing, "codex", True, False)
        self.assertFalse(missing.exists())

    def test_hermes_manifest_scalars_parse_as_yaml(self) -> None:
        # Hermes refused v0.3.0's plugin.yaml: an unquoted ": " inside a value is a YAML error.
        manifest = ROOT / "plugins" / "hermes" / "ai-timesense" / "plugin.yaml"
        for n, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
            key, sep, value = line.partition(": ")
            value = value.strip()
            if not sep or line.startswith((" ", "-", "#")) or value[:1] in ("\"", "'"):
                continue
            self.assertNotIn(": ", value, msg=f"{manifest.relative_to(ROOT)}:{n}: quote the {key} value; "
                             "an unquoted ': ' makes Hermes reject the manifest")

    def test_installer_backs_up_the_original_settings_once(self) -> None:
        cfg = Path(self.tmp.name) / "settings.json"
        original = '{\n    "model": "opus",\n    "hooks": {}\n}\n'
        cfg.write_text(original, encoding="utf-8")
        backup = cfg.with_name("settings.json" + installer.BACKUP_SUFFIX)
        with contextlib.redirect_stdout(io.StringIO()):
            installer.install_hook_json(cfg, "claude", False, False)
            self.assertEqual(backup.read_text(encoding="utf-8"), original)
            installer.install_hook_json(cfg, "claude", True, False)
            installer.install_hook_json(cfg, "claude", False, False)
        self.assertEqual(backup.read_text(encoding="utf-8"), original, msg="later installs must keep the pre-install copy")
        fresh = Path(self.tmp.name) / "new" / "hooks.json"
        with contextlib.redirect_stdout(io.StringIO()):
            installer.install_hook_json(fresh, "codex", False, False)
        self.assertFalse(fresh.with_name("hooks.json" + installer.BACKUP_SUFFIX).exists(), msg="nothing to back up")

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
