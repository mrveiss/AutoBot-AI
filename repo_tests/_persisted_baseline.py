# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tree-wide side of the persisted-concept guard: the scan and the backlog (#17450).

Regenerate the backlog, from the repository root::

    python3 -m repo_tests._persisted_baseline               # from the working tree
    python3 -m repo_tests._persisted_baseline origin/main   # that commit plus this tree's own changes

Only tracked files are read: ``git add`` new files first. A run that reads fewer modules than the
reach floor declared here writes nothing.

A regeneration is for a change to the detector. A change to product code edits single lines: the
backlog takes no new entries.
"""

from __future__ import annotations

import gc
import sys
from pathlib import Path
from typing import Iterator

from repo_tests._paths import repo_root
from repo_tests._persisted_caches import TRUE_CACHES
from repo_tests._persisted_concepts import concept_scope, persisted_in
from repo_tests._reach import declare
from repo_tests.store_authority_test import _declared_write_sites

from autobot_shared.git_probe import run_git
from tools.lint._scan_helpers import tracked_paths_if_any

REPO_ROOT = repo_root()
BASELINE = "repo_tests/persisted_concepts_baseline.txt"
_HEADER = """# Persisted concepts with no store_authority entry, as of 2026-12-29 (#17450).
#
# RECORDS, it does not DECLARE. Shrink-only: a line leaves when a store_authority entry lists every module
# that persists the concept among its write_sites, or when the concept is gone. A moved store replaces its
# own line; nothing else is added. repo_tests/_persisted_concepts.py says what a line means and what the
# scan cannot see; repo_tests/_persisted_baseline.py regenerates the file.
"""


def _git(*args: str) -> str:
    return run_git(args, cwd=REPO_ROOT, check=True).stdout


def _listed(*args: str) -> list[str]:
    return [path for path in _git(*args).split("\0") if path.endswith(".py")]


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def _at(ref: str, paths: list[str]) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of each of *paths* at *ref*, read by one git process."""
    asked = "".join(f"{ref}:{path}\n" for path in paths).encode()
    answer = run_git(["cat-file", "--batch"], cwd=REPO_ROOT, check=True, input=asked, text=False, encoding=None).stdout
    start = 0
    for path in paths:
        body = answer.index(b"\n", start) + 1
        end = body + int(answer[start:body].split()[2])
        yield path, answer[body:end].decode("utf-8")
        start = end + 1


def product_modules(root: Path) -> list[str]:
    """Every tracked product module under *root*; none for an empty tree, which is the guard's reach to refuse."""
    return [path for path in tracked_paths_if_any(root, "*.py") if concept_scope(path)]


#: On modules read, not on concepts found: a scan that stops reading reports a clean tree.
REACH = declare(
    "persisted-concepts-17450",
    discover=product_modules,
    what="tracked product Python modules",
    growth=300,
    floor=4553,  # mid-window: population 4703, window (4403, 4703); pins until it lands (#19676)
)


def sources(ref: str | None = None) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of every product module: the working tree, or *ref* with this tree's changes on it."""
    if ref is None:
        yield from ((path, _read(path)) for path in product_modules(REPO_ROOT) if (REPO_ROOT / path).is_file())
        return
    base = _git("merge-base", "HEAD", ref).strip()
    mine = set(_listed("diff", "-z", "--name-only", "--no-renames", base))
    theirs = set(_listed("ls-tree", "-r", "-z", "--name-only", ref))
    yield from _at(ref, sorted(path for path in theirs - mine if concept_scope(path)))
    yield from ((path, _read(path)) for path in sorted(mine) if concept_scope(path) and (REPO_ROOT / path).is_file())


def scan(modules: Iterator[tuple[str, str]]) -> tuple[dict[str, frozenset[str]], int]:
    """``concept -> modules that persist it`` for the whole of *modules*, and the number read."""
    found: dict[str, set[str]] = {}
    read = 0
    collecting = gc.isenabled()
    gc.disable()  # syntax trees hold no cycles, and collecting over thousands of them costs a fifth of the scan
    try:
        for path, text in modules:
            read += 1
            for concept in persisted_in(text, path):
                found.setdefault(concept, set()).add(path)
    finally:
        if collecting:
            gc.enable()
    return {concept: frozenset(paths) for concept, paths in found.items()}, read


def undeclared(found: dict[str, frozenset[str]], declared: set[str], caches: dict = TRUE_CACHES) -> set[str]:
    return {concept for concept, paths in found.items() if paths - declared and concept not in caches}


def main(argv: list[str]) -> None:
    found, read = scan(sources(argv[0] if argv else None))
    if read < REACH.floor:
        raise SystemExit(f"read {read} modules, fewer than the floor of {REACH.floor}; {BASELINE} is left as it was")
    entries = sorted(undeclared(found, _declared_write_sites()))
    Path(REPO_ROOT / BASELINE).write_text(_HEADER + "".join(f"{e}\n" for e in entries), encoding="utf-8")
    sys.stdout.write(f"{len(entries)} entries from {read} modules\n")


if __name__ == "__main__":
    main(sys.argv[1:])
