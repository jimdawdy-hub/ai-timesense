#!/usr/bin/env python3
"""Safe installer/uninstaller for ai-timesense hooks & plugins.

Merges cleanly into existing hook configs (never clobbers other hooks), writes
JSON atomically, activates Hermes plugins via `hermes plugins enable`, and
supports --dry-run, --agent all|claude|codex|hermes|antigravity, and --uninstall.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
IGNORE_PATTERNS = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store")
_HOOK_CMD_RE = re.compile(r"timesense\.py\b.*\bhook\s+--agent\s+(claude|codex|antigravity|hermes|generic)\b")


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} root must be a JSON object")
    return data


BACKUP_SUFFIX = ".bak-ai-timesense"


def _backup_once(path: Path, dry_run: bool) -> None:
    """Keep a copy of the user's file as it was before ai-timesense first changed it.

    Later installs leave that copy alone, so it always holds the pre-install version.
    """
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not path.exists() or backup.exists():
        return
    if dry_run:
        print(f"[dry-run] would back up {path} -> {backup}")
        return
    shutil.copy2(path, backup)
    print(f"backed up {path} -> {backup}")


def _save_json(path: Path, data: dict[str, Any], dry_run: bool) -> None:
    _backup_once(path, dry_run)
    if dry_run:
        print(f"[dry-run] would write {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f"updated {path}")


def _is_timesense_hook(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = str(entry.get("command", ""))
    return bool(_HOOK_CMD_RE.search(cmd))


def _remove_marked_entries(entries: list[Any]) -> list[Any]:
    kept = []
    for group in entries:
        if isinstance(group, dict) and isinstance(group.get("hooks"), list):
            filtered = [h for h in group["hooks"] if not _is_timesense_hook(h)]
            if filtered:
                new_group = dict(group)
                new_group["hooks"] = filtered
                kept.append(new_group)
        elif not _is_timesense_hook(group):
            kept.append(group)
    return kept


def _build_hook_command(script: Path, agent: str, cli_event: str) -> str:
    py = shlex.quote(sys.executable)
    sc = shlex.quote(str(script))
    return f"{py} {sc} hook --agent {agent} --event {cli_event}"


def _install_skill_file(skill_dst: Path, uninstall: bool, dry_run: bool) -> None:
    src = ROOT / "core" / "SKILL.md"
    if uninstall:
        if skill_dst.exists() or skill_dst.is_symlink():
            if dry_run:
                print(f"[dry-run] would remove {skill_dst.parent}")
            else:
                shutil.rmtree(skill_dst.parent, ignore_errors=True)
                print(f"removed {skill_dst.parent}")
        return
    if dry_run:
        print(f"[dry-run] would copy {src} -> {skill_dst}")
        return
    skill_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, skill_dst)
    print(f"installed {skill_dst}")


def manifest_events(agent: str) -> list[tuple[str, str]]:
    """(harness event, --event value) pairs from the plugin's own hooks.json.

    The plugin manifest is the one list of hooked events, so a quick install and a
    marketplace install always hook the same events.
    """
    data = json.loads((ROOT / "plugins" / agent / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    pairs = []
    for event_key, groups in data["hooks"].items():
        match = re.search(r"--event (\S+)", groups[0]["hooks"][0]["command"])
        if match is None:
            raise ValueError(f"plugins/{agent}/hooks/hooks.json: {event_key} command has no --event")
        pairs.append((event_key, match.group(1)))
    return pairs


def install_hook_json(
    config_path: Path,
    agent: str,
    uninstall: bool,
    dry_run: bool,
    *,
    skill_dst: Path | None = None,
    codex_config_path: Path | None = None,
) -> None:
    if uninstall and not config_path.exists():
        if skill_dst is not None:
            _install_skill_file(skill_dst, True, dry_run)
        return

    data = _load_json(config_path)
    raw_hooks = data.get("hooks")
    if raw_hooks is None:
        hooks: dict[str, Any] = {}
        if not uninstall:
            data["hooks"] = hooks
    elif isinstance(raw_hooks, dict):
        hooks = raw_hooks
    else:
        raise ValueError(f"{config_path}: 'hooks' must be a JSON object")

    script = ROOT / "core" / "timesense.py"

    for event_key, cli_event in manifest_events(agent):
        existing = hooks.get(event_key, [])
        if not isinstance(existing, list):
            existing = []
        cleaned = _remove_marked_entries(existing)
        if not uninstall:
            cleaned.append({
                "hooks": [
                    {
                        "type": "command",
                        "command": _build_hook_command(script, agent, cli_event),
                        "timeout": 5,
                    }
                ]
            })
        if cleaned:
            hooks[event_key] = cleaned
        else:
            hooks.pop(event_key, None)

    if uninstall and not hooks:
        data.pop("hooks", None)

    _save_json(config_path, data, dry_run)

    if skill_dst is not None:
        _install_skill_file(skill_dst, uninstall, dry_run)

    if not uninstall and agent == "codex":
        cfg = codex_config_path or (Path.home() / ".codex" / "config.toml")
        cfg_text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        # Hooks are a stable Codex feature, on unless config.toml turns them off.
        if re.search(r"^\s*hooks\s*=\s*false\b", cfg_text, re.MULTILINE):
            print(f"warning: {cfg} turns hooks off (`hooks = false`); ai-timesense needs them on.")
        print("note: run `codex` and approve the new hook hash in /hooks once.")


def _remove_path(dst: Path, dry_run: bool) -> None:
    if not (dst.exists() or dst.is_symlink()):
        return
    if dry_run:
        print(f"[dry-run] would remove {dst}")
        return
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    else:
        shutil.rmtree(dst)
    print(f"removed {dst}")


def install_hermes(uninstall: bool, dry_run: bool, *, plugins_dir: Path | None = None) -> None:
    src = ROOT / "plugins" / "hermes" / "ai-timesense"
    dst = (plugins_dir or (Path.home() / ".hermes" / "plugins")) / "ai-timesense"
    hermes_bin = shutil.which("hermes")

    if uninstall:
        if hermes_bin:
            if dry_run:
                print("[dry-run] would run `hermes plugins disable ai-timesense`")
            else:
                subprocess.run([hermes_bin, "plugins", "disable", "ai-timesense"], check=False)
        _remove_path(dst, dry_run)
        return

    if dry_run:
        print(f"[dry-run] would copy {src} -> {dst}")
        if hermes_bin:
            print("[dry-run] would run `hermes plugins enable ai-timesense`")
        return

    dst.parent.mkdir(parents=True, exist_ok=True)
    _remove_path(dst, dry_run=False)
    shutil.copytree(src, dst, ignore=IGNORE_PATTERNS)
    print(f"installed {dst}")

    if hermes_bin:
        res = subprocess.run([hermes_bin, "plugins", "enable", "ai-timesense"], check=False)
        if res.returncode != 0:
            print("warning: `hermes plugins enable ai-timesense` failed; enable it manually in ~/.hermes/config.yaml.")
    else:
        print("note: add `ai-timesense` to `plugins.enabled` in ~/.hermes/config.yaml.")
    print("note: restart Hermes to load the plugin.")


def install_antigravity(uninstall: bool, dry_run: bool, *, plugins_dir: Path | None = None) -> None:
    src = ROOT / "plugins" / "antigravity"
    dst = (plugins_dir or (Path.home() / ".gemini" / "config" / "plugins")) / "ai-timesense"
    if uninstall:
        _remove_path(dst, dry_run)
        return

    if dry_run:
        print(f"[dry-run] would copy {src} -> {dst}")
        return

    dst.parent.mkdir(parents=True, exist_ok=True)
    _remove_path(dst, dry_run=False)
    shutil.copytree(src, dst, ignore=IGNORE_PATTERNS)
    print(f"installed {dst}")


def _ensure_synced(dry_run: bool) -> None:
    sync_script = ROOT / "scripts" / "sync.py"
    if not sync_script.exists():
        return
    args = [sys.executable, str(sync_script)]
    if dry_run:
        args.append("--check")
    res = subprocess.run(args, capture_output=True, text=True, check=False)
    if res.returncode != 0 and dry_run:
        print("warning: plugin bundles are out of sync with core/ (run `python3 scripts/sync.py`).", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall ai-timesense")
    parser.add_argument(
        "--agent",
        choices=("all", "claude", "codex", "hermes", "antigravity"),
        default="all",
    )
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if not args.uninstall:
        _ensure_synced(args.dry_run)

    targets = ["claude", "codex", "hermes", "antigravity"] if args.agent == "all" else [args.agent]
    for target in targets:
        if target == "claude":
            install_hook_json(
                Path.home() / ".claude" / "settings.json",
                "claude",
                args.uninstall,
                args.dry_run,
                skill_dst=Path.home() / ".claude" / "skills" / "ai-timesense" / "SKILL.md",
            )
        elif target == "codex":
            install_hook_json(
                Path.home() / ".codex" / "hooks.json",
                "codex",
                args.uninstall,
                args.dry_run,
                skill_dst=Path.home() / ".codex" / "skills" / "ai-timesense" / "SKILL.md",
            )
        elif target == "hermes":
            install_hermes(args.uninstall, args.dry_run)
        elif target == "antigravity":
            install_antigravity(args.uninstall, args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
