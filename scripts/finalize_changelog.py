#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Finish the git-cliff CHANGELOG.md index so it matches the per-version file (#22752).

git-cliff runs before the release tag exists, so without ``--tag`` it files every
commit since the last release under ``## [Unreleased]`` (the v0.11.0 PR carried
14.8k lines there and no ``## [0.11.0]`` heading). The workflow now passes
``--tag``; this script then enforces what cliff cannot:

* every released section's date is the one its ``changelog/v<X>.md`` carries (cliff re-cuts old tags), and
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

_DROPPED = None  # stands in for a duplicate bullet until _drop_duplicates removes it
_HEADING = re.compile(r"^## \[(?P<ver>[^\]]+)\] - (?P<date>\d{4}-\d{2}-\d{2})\s*$")


def version_file_date(version_file_text: str, version: str) -> str:
    """Return the date of the ``## [<version>] - <date>`` heading in the per-version file."""
    bare = version.lstrip("v")
    for line in version_file_text.splitlines():
        m = _HEADING.match(line)
        if m and m.group("ver").lstrip("v") == bare:
            return m.group("date")
    raise ValueError(f"per-version file has no '## [{version}] - <date>' heading")


def released_dates(changelog_dir: Path) -> dict[str, str]:
    """Map bare version -> date for every ``changelog/v<X>.md`` that carries its heading."""
    dates: dict[str, str] = {}
    for path in sorted(changelog_dir.glob("v*.md")):
        try:
            dates[path.stem.lstrip("v")] = version_file_date(path.read_text(encoding="utf-8"), path.stem)
        except ValueError:
            continue  # not a per-version notes file; the target version is checked in main()
    return dates


def finalize(text: str, version: str, date: str, dates: dict[str, str] | None = None) -> str:
    """Date released sections from their per-version files, dedupe every section's bullets.

    ``[version]`` takes ``date``; any other section with an entry in ``dates`` takes that date
    (git-cliff re-cuts released tags on every run, so they need the same treatment). Requires the
    ``[version]`` section to exist and ``[Unreleased]`` to be empty.
    """
    bare = version.lstrip("v")
    dates = {**(dates or {}), bare: date}
    out: list[str | None] = []
    section = None
    seen: set[str] = set()
    found = False
    unreleased_bullets = 0
    for line in text.splitlines():
        if line.startswith("## "):
            m = _HEADING.match(line)
            section = m.group("ver") if m else line[3:].strip("[] ")
            seen = set()
            if m and m.group("ver") in dates:
                found = found or m.group("ver") == bare
                line = f"## [{section}] - {dates[section]}"
        elif line.startswith("- "):
            unreleased_bullets += section == "Unreleased"
            line = _DROPPED if line in seen else line
            seen.add(line)
        out.append(line)
    _require(found, unreleased_bullets, bare)
    return _drop_duplicates(out)


def _require(found: bool, unreleased_bullets: int, bare: str) -> None:
    """Fail loudly when cliff did not cut the release section or left entries under [Unreleased]."""
    if not found:
        raise ValueError(f"CHANGELOG.md has no '## [{bare}]' section (git-cliff ran without --tag?)")
    if unreleased_bullets:
        raise ValueError(f"{unreleased_bullets} entries left under [Unreleased] after cutting {bare}")


def _drop_duplicates(lines: list[str | None]) -> str:
    """Remove each duplicate bullet with the blank line that separated it from the bullet above.

    Only that one blank goes: git-cliff's own double blank before a ``###`` heading is kept, so a
    release run does not reflow every older section.
    """
    res: list[str] = []
    for line in lines:
        if line is _DROPPED:
            if res and res[-1] == "":
                res.pop()
            continue
        res.append(line)
    # Exactly one newline at the end, whatever git-cliff left there (#19535).
    return "\n".join(res).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True, help="Release tag, e.g. v0.11.0")
    args = parser.parse_args()
    tag = f"v{args.version.lstrip('v')}"
    vfile = CHANGELOG_DIR / f"{tag}.md"
    date = version_file_date(vfile.read_text(encoding="utf-8"), tag)
    text = finalize(CHANGELOG.read_text(encoding="utf-8"), tag, date, released_dates(CHANGELOG_DIR))
    CHANGELOG.write_text(text, encoding="utf-8")
    print(f"CHANGELOG.md: [{tag.lstrip('v')}] - {date}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
