#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Strip the ``generated_at`` stamp from ``.secrets.baseline`` and sort its entries (#22758).

detect-secrets stamps every rewrite with ``generated_at``, so two PRs touching
the baseline conflict on that one line. The stamp is not a verdict; the audited
entries are the state. This script is the strip step after scan and audit.

Usage::

    python3 pipeline-scripts/normalize_secrets_baseline.py [--check] [PATH ...]

Default rewrites the file in place (exit 1 when it had to change, so the
pre-commit hook asks for a re-stage). ``--check`` only reports.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_PATH = ".secrets.baseline"
STAMP_KEY = "generated_at"


def _entry_key(entry: dict) -> tuple[str, str]:
    """detect-secrets' own order inside one file's list."""
    return (str(entry.get("hashed_secret", "")), str(entry.get("type", "")))


def normalize(baseline: dict) -> dict:
    """Return the baseline without the stamp, files and entries sorted."""
    out = {k: v for k, v in baseline.items() if k != STAMP_KEY}
    results = baseline.get("results", {})
    out["results"] = {path: sorted(results[path], key=_entry_key) for path in sorted(results)}
    return out


def render(baseline: dict) -> str:
    """The serialised form the committed file uses."""
    return json.dumps(baseline, indent=2) + "\n"


def normalization_problems(baseline: dict) -> list[str]:
    """Reasons the baseline is not normalized; empty when it is."""
    found = []
    if STAMP_KEY in baseline:
        found.append(f"carries a {STAMP_KEY} stamp")
    if render(normalize(baseline)) != render({k: v for k, v in baseline.items() if k != STAMP_KEY}):
        found.append("results entries are not sorted")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("paths", nargs="*", default=[DEFAULT_PATH])
    args = parser.parse_args(argv)
    status = 0
    for name in args.paths:
        path = Path(name)
        data = json.loads(path.read_text(encoding="utf-8"))
        bad = normalization_problems(data)
        if not bad:
            continue
        status = 1
        sys.stderr.write(f"{name}: " + "; ".join(bad) + "\n")
        if not args.check:
            path.write_text(render(normalize(data)), encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
