#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rank the test modules that grew a pytest worker the most (#23051).

Reads the ``rss-<worker>.jsonl`` files ``repo_tests/worker_rss_growth.py`` wrote and prints, for one shard, the top N
growers and the highest worker peak, each module's intervals on a worker summed. Records whose meter could not be
read are counted and named, never folded into the ranking as zero growth. Stdlib only: it runs on the bare runner after
the suite.

Usage: rss_growth_report.py RSS_DIR [--top N] [--label TEXT]   (markdown on stdout)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOP_DEFAULT = 20


def load_growth_records(directory: Path, skipped: list[str] | None = None) -> list[dict]:
    """Every record of every worker file; none found or an unreadable file raises, never reads as an empty set.

    A line that does not parse (a write that was cut off) is left out and added to ``skipped``.
    """
    files = sorted(directory.rglob("rss-*.jsonl"))  # one folder per pytest session (backend, slm)
    if not files:
        raise FileNotFoundError(f"no rss-*.jsonl under {directory}: the plugin recorded nothing")
    rows: list[dict] = []
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            try:
                rows.append({**json.loads(line), "session": str(path.parent)})
            except json.JSONDecodeError:
                if skipped is not None:
                    skipped.append(line)
    return rows


def _per_module(measured: list[dict]) -> list[dict]:
    """One row per module and worker: loadscope schedules by class, so a module can have several intervals."""
    totals: dict[tuple, dict] = {}
    for r in measured:
        key = (r.get("session"), r["module"], r["worker"])
        seen = totals.get(key)
        if seen is None:
            totals[key] = dict(r)
            continue
        seen["delta_kb"] += r["delta_kb"]
        seen["tests"] += r["tests"]
        seen["end_kb"] = r["end_kb"]  # a worker's file is in the order it ran
    return list(totals.values())


def render(rows: list[dict], top: int, label: str, skipped: int = 0) -> str:
    measured = [r for r in rows if r["delta_kb"] is not None]
    unmeasured = len(rows) - len(measured)
    ranked = sorted(_per_module(measured), key=lambda r: r["delta_kb"], reverse=True)[:top]
    peaks = [r["peak_kb"] for r in measured if r["peak_kb"] is not None]
    lines = [
        f"### Worker memory growth per test module: {label}",
        "",
        f"{len(measured)} module records measured, {unmeasured} with an unreadable meter; "
        f"highest worker peak {max(peaks) // 1024 if peaks else 'unknown'} MiB.",
        *([f"{skipped} lines did not parse and were skipped."] if skipped else []),
        "",
        "| # | module | worker | growth MiB | end MiB | tests |",
        "|---|---|---|---|---|---|",
    ]
    for rank, r in enumerate(ranked, start=1):
        cells = (rank, r["module"], r["worker"], r["delta_kb"] // 1024, r["end_kb"] // 1024, r["tests"])
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--top", type=int, default=TOP_DEFAULT)
    parser.add_argument("--label", default="this shard")
    args = parser.parse_args(argv)
    skipped: list[str] = []
    try:
        rows = load_growth_records(args.directory, skipped)
    except FileNotFoundError as exc:
        # A scoped stack shard may run no test, and a measurement never decides the shard's verdict: say so, loudly.
        sys.stdout.write(f"No worker memory growth records for {args.label}: {exc}\n")
        sys.stderr.write(f"::warning title=rss growth report::{exc}\n")
        return 0
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"::error title=rss growth report::{exc}\n")
        return 1
    sys.stdout.write(render(rows, args.top, args.label, len(skipped)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
