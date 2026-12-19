#!/usr/bin/env python3
"""Sync canonical core files into each standalone plugin directory.

Run with --check in CI/tests to verify zero drift between core/ and plugins/,
including version parity across plugin manifests.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE_PY = ROOT / "core" / "timesense.py"
CORE_SKILL = ROOT / "core" / "SKILL.md"

PY_TARGETS = (
    ROOT / "plugins" / "claude" / "scripts" / "timesense.py",
    ROOT / "plugins" / "codex" / "scripts" / "timesense.py",
    ROOT / "plugins" / "antigravity" / "scripts" / "timesense.py",
    ROOT / "plugins" / "hermes" / "ai-timesense" / "timesense_core.py",
)

SKILL_TARGETS = (
    ROOT / "plugins" / "claude" / "skills" / "ai-timesense" / "SKILL.md",
    ROOT / "plugins" / "codex" / "skills" / "ai-timesense" / "SKILL.md",
    ROOT / "plugins" / "antigravity" / "skills" / "ai-timesense" / "SKILL.md",
    ROOT / "plugins" / "hermes" / "ai-timesense" / "skills" / "ai-timesense" / "SKILL.md",
)

JSON_MANIFESTS = (
    ROOT / "plugins" / "claude" / ".claude-plugin" / "plugin.json",
    ROOT / "plugins" / "codex" / ".codex-plugin" / "plugin.json",
)
YAML_MANIFEST = ROOT / "plugins" / "hermes" / "ai-timesense" / "plugin.yaml"


def _core_version() -> str:
    text = CORE_PY.read_text(encoding="utf-8")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise RuntimeError("VERSION not found in core/timesense.py")
    return m.group(1)


def _check_versions() -> list[str]:
    expected = _core_version()
    mismatches: list[str] = []
    for manifest in JSON_MANIFESTS:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data.get("version") != expected:
            mismatches.append(f"{manifest.relative_to(ROOT)} (found {data.get('version')!r}, expected {expected!r})")
    yaml_text = YAML_MANIFEST.read_text(encoding="utf-8")
    m = re.search(r"^version:\s*(\S+)", yaml_text, re.MULTILINE)
    found = m.group(1) if m else None
    if found != expected:
        mismatches.append(f"{YAML_MANIFEST.relative_to(ROOT)} (found {found!r}, expected {expected!r})")
    return mismatches


def sync(check: bool = False) -> int:
    drift: list[Path] = []
    pairs = [(CORE_PY, dst) for dst in PY_TARGETS] + [(CORE_SKILL, dst) for dst in SKILL_TARGETS]

    for src, dst in pairs:
        src_bytes = src.read_bytes()
        dst_bytes = dst.read_bytes() if dst.exists() else None
        if src_bytes != dst_bytes:
            if check:
                drift.append(dst.relative_to(ROOT))
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                print(f"synced {dst.relative_to(ROOT)}")

    if check:
        version_mismatches = _check_versions()
        if drift or version_mismatches:
            if drift:
                print("Drift detected in:", file=sys.stderr)
                for item in drift:
                    print(f"  - {item}", file=sys.stderr)
            if version_mismatches:
                print("Version mismatches:", file=sys.stderr)
                for item in version_mismatches:
                    print(f"  - {item}", file=sys.stderr)
            return 1
        print("All plugin copies and manifest versions match core/.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync core/ into standalone plugin bundles")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if any copy or version differs from core/")
    args = parser.parse_args()
    return sync(check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
