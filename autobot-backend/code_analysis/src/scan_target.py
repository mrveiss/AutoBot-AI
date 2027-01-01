# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the code-analysis tools scan: one root, one set of patterns, and never nothing (#14582).

The root comes from the caller or ``--root``; it defaults to the working directory, which is
how ``run_code_analysis.py`` names its target. No tool assumes a folder layout.
"""

import argparse
from pathlib import Path
from typing import Any, Iterator, List, Sequence, Tuple

from utils.file_categorization import is_skipped_path

PYTHON_PATTERNS: Tuple[str, ...] = ("**/*.py",)
FRONTEND_PATTERNS: Tuple[str, ...] = (
    "**/*.js",
    "**/*.ts",
    "**/*.jsx",
    "**/*.tsx",
    "**/*.vue",
    "**/*.svelte",
    "**/*.html",
)


class NothingScanned(RuntimeError):
    """No file matched, so a report would say "clean" about code nobody read."""


def matching_files(root: "str | Path", patterns: Sequence[str]) -> Iterator[Path]:
    """Each file under *root* that a pattern selects, once, outside the skipped directories."""
    base, seen = Path(root), set()
    for pattern in patterns:
        for path in base.glob(pattern):
            if path not in seen and path.is_file() and not is_skipped_path(path, base):
                seen.add(path)
                yield path


def require_files(root: "str | Path", patterns: Sequence[str]) -> None:
    """Raise :class:`NothingScanned` when *patterns* select no file under *root*."""
    if next(matching_files(root, patterns), None) is None:
        raise NothingScanned(f"no file under {str(root)!r} matches {list(patterns)}")


def only_matching(findings: Sequence[Any], root: "str | Path", patterns: Sequence[str]) -> List[Any]:
    """The *findings* whose ``file_path`` is one of the files *patterns* select under *root*."""
    selected = {path.resolve() for path in matching_files(root, patterns)}
    return [finding for finding in findings if Path(finding.file_path).resolve() in selected]


def scan_target(
    patterns: Sequence[str] = PYTHON_PATTERNS, argv: "Sequence[str] | None" = None
) -> Tuple[str, List[str]]:
    """``(root, patterns)`` for a command-line run: ``--root`` and ``--pattern``, checked to select something."""
    parser = argparse.ArgumentParser(description="Code analysis")
    parser.add_argument("--root", default=".", help="directory to analyse (default: the working directory)")
    parser.add_argument("--pattern", action="append", help="glob below the root; may be repeated")
    args = parser.parse_args(argv)
    chosen = args.pattern or list(patterns)
    require_files(args.root, chosen)
    return args.root, chosen
