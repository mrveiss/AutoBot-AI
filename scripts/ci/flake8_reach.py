#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Narrow a changed-file list to the files flake8 reaches when it recurses the whole tree (#22918).

The pull-request pre-flight lints only the files a change touched, but flake8 applies ``exclude`` while it
RECURSES, not to a path named on the command line (see the long comment in ``.flake8``). Handing it a changed
file under an excluded tree would lint a file the whole-tree run skips, so the two modes would disagree. This
filter reads ``.flake8`` and drops exactly what recursion would have pruned, so a diff-scoped run is a strict
subset of the whole-tree run.

Usage: flake8_reach.py [--config PATH] < changed-files   (one repo-relative path per line; reached ones are printed)
"""

from __future__ import annotations

import argparse
import configparser
import fnmatch
import sys
from pathlib import Path

DEFAULT_CONFIG = ".flake8"


def exclude_patterns(config_text: str) -> list[str]:
    """The ``exclude =`` entries of a flake8 config, verbatim; comments and blanks dropped."""
    parser = configparser.ConfigParser()
    parser.read_string(config_text)
    raw = parser["flake8"].get("exclude", "")
    entries = (entry.strip() for line in raw.splitlines() for entry in line.split(","))
    return [entry for entry in entries if entry and not entry.startswith("#")]


def is_pruned(rel: str, patterns: list[str]) -> bool:
    """True when recursion would not reach ``rel``.

    An entry with a separator is anchored at the config's directory and prunes that subtree; a bare entry
    matches any path component, which is how flake8 compares a basename at every depth.
    """
    for pattern in patterns:
        if "/" in pattern:
            if (rel + "/").startswith(pattern.rstrip("/") + "/"):
                return True
        elif any(fnmatch.fnmatch(part, pattern) for part in Path(rel).parts):
            return True
    return False


def reached(paths: list[str], patterns: list[str]) -> list[str]:
    """The paths flake8 would lint on a whole-tree run, order preserved."""
    return [p for p in paths if not is_pruned(p, patterns)]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    patterns = exclude_patterns(Path(args.config).read_text(encoding="utf-8"))
    paths = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    for path in reached(paths, patterns):
        sys.stdout.write(f"{path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
