#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Finish the git-cliff CHANGELOG.md index so it matches the per-version file (#22752).

git-cliff runs before the release tag exists, so without ``--tag`` it files every
commit since the last release under ``## [Unreleased]`` (the v0.11.0 PR carried
14.8k lines there and no ``## [0.11.0]`` heading). The workflow now passes
``--tag``; this script then enforces what cliff cannot:

* the release section's date is the one ``changelog/{tag}.md`` carries, and
* a bullet appears once per section (the same commit subject reached cliff via
  more than one commit, e.g. "Regenerate api types ... (#22726)" twice).

Usage:
    python scripts/finalize_changelog.py --version v0.11.0
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = REPO_ROOT / "CHANGELOG.md"
CHANGELOG_DIR = REPO_ROOT / "changelog"

_HEADING = re.compile(r"^## \[(?P<ver>[^\]]+)\] - (?P<date>\d{4}-\d{2}-\d{2})\s*$")


def version_file_date(version_file_text: str, version: str) -> str:
    """Return the date of the ``## [<version>] - <date>`` heading in the per-version file."""
    bare = version.lstrip("v")
    for line in version_file_text.splitlines():
        m = _HEADING.match(line)
        if m and m.group("ver").lstrip("v") == bare:
            return m.group("date")
    raise ValueError(f"per-version file has no '## [{version}] - <date>' heading")


def finalize(text: str, version: str, date: str) -> str:
    """Date the ``[version]`` section, dedupe its bullets, require ``[Unreleased]`` empty."""
    bare = version.lstrip("v")
    out: list[str] = []
    section = None
    seen: set[str] = set()
    found = False
    unreleased_bullets = 0
    for line in text.splitlines():
        if line.startswith("## "):
            m = _HEADING.match(line)
            section = m.group("ver") if m else line[3:].strip("[] ")
            seen = set()
            if m and m.group("ver") == bare:
                found = True
                line = f"## [{bare}] - {date}"
        elif line.startswith("- "):
            if section == "Unreleased":
                unreleased_bullets += 1
            if section == bare:
                if line in seen:
                    continue
                seen.add(line)
        out.append(line)
    if not found:
        raise ValueError(f"CHANGELOG.md has no '## [{bare}]' section (git-cliff ran without --tag?)")
    if unreleased_bullets:
        raise ValueError(f"{unreleased_bullets} entries left under [Unreleased] after cutting {bare}")
    return _collapse_blank_runs(out)


def _collapse_blank_runs(lines: list[str]) -> str:
    """Drop the blank lines a removed duplicate bullet leaves behind."""
    res: list[str] = []
    for line in lines:
        if line == "" and len(res) >= 2 and res[-1] == "" and res[-2] == "":
            continue
        res.append(line)
    return "\n".join(res) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True, help="Release tag, e.g. v0.11.0")
    args = parser.parse_args()
    tag = f"v{args.version.lstrip('v')}"
    vfile = CHANGELOG_DIR / f"{tag}.md"
    date = version_file_date(vfile.read_text(encoding="utf-8"), tag)
    CHANGELOG.write_text(finalize(CHANGELOG.read_text(encoding="utf-8"), tag, date), encoding="utf-8")
    print(f"CHANGELOG.md: [{tag.lstrip('v')}] - {date}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
