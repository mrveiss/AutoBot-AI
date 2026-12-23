#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fail when a tracked file holds a key-shaped literal (#23632).

Credentials live in the secrets manager, so the tree holds no value a secret scanner would report,
example and test keys included. Build one at run time with ``autobot_shared.fake_credentials``.

Usage: ``git ls-files -z | python3 pipeline-scripts/keyshaped_literals.py``, from the repository root.
Stdlib only. The unfiltered pre-commit gate runs it, behind the required ``verify-precommit-config``
context, so a docs-only change cannot skip it.
There is no allow-list and no baseline. A hit names file, line and shape, never the value.

What this cannot see, so a clean run is read correctly: files that are not UTF-8 text are skipped; a
shape not listed in ``SHAPES`` passes; so does a body shorter than its pattern asks (``sk-test123``),
and an AWS secret key that is neither assigned to a name saying so nor the documentation example.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

#: A value is its provider prefix plus its body; a prefix alone, or a run-time concatenation, is not one.
#: ``jwt`` is ``autobot_shared.jwt_shape.JWT_RE``, copied to stay stdlib-only; the test holds them equal.
SHAPES: dict[str, re.Pattern[str]] = {
    name: re.compile(pattern)
    for name, pattern in {
        "aws-access-key-id": r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])",
        "aws-secret-access-key": (
            r"(?i:aws_?secret_?(?:access_?)?key)[\"']?\s*[:=]\s*[\"']?" r"[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+])"
        ),
        # Bounded: an open-ended prefix before a literal suffix backtracks quadratically on a long line.
        "aws-example-secret-key": "wJalr" + "XUtnFEMI|[A-Za-z0-9/+]{20,64}EXAMPLE" + "KEY",
        "sk-api-key": r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}",
        "stripe-key": r"(?<![A-Za-z0-9])(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}",
        "github-token": r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,}",
        "gitlab-token": r"glpat-[0-9A-Za-z_-]{20,}",
        "slack-token": r"xox[abposr]-[0-9A-Za-z-]{10,}",
        "slack-webhook": r"hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+",
        "google-api-key": r"AIza[0-9A-Za-z_-]{30,}",
        "huggingface-token": r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}",
        "npm-token": r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36}",
        "sendgrid-key": r"SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}",
        "telegram-bot-token": r"(?<![0-9])[0-9]{8,10}:AA[A-Za-z0-9_-]{33}",
        "jwt": (
            r"(?<![A-Za-z0-9_-])(?:(?!\beyJ)[A-Za-z0-9_-])*+"
            r"(?P<jwt>\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b)"
        ),
        "pem-private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----",
    }.items()
}


def findings(text: str) -> list[tuple[int, str]]:
    """``(line, shape)`` for every key-shaped literal in *text*."""
    return sorted(
        (text.count("\n", 0, match.start()) + 1, name)
        for name, pattern in SHAPES.items()
        for match in pattern.finditer(text)
    )


def scan(root: Path, paths: list[str]) -> tuple[int, list[str]]:
    """``(files read, hits)`` over *paths*, relative to *root*."""
    read, hits = 0, []
    for rel in paths:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue  # binary asset, a path deleted in the working tree, or a submodule link
        read += 1
        hits += [f"{rel}:{line} {shape}" for line, shape in findings(text)]
    return read, hits


def main() -> int:
    paths = [path for path in sys.stdin.buffer.read().decode("utf-8").split("\0") if path]
    read, hits = scan(Path.cwd(), paths)
    if not paths or read < len(paths) * 0.9:
        sys.stderr.write(f"keyshaped-literals: read only {read} of {len(paths)} files; nothing was proven\n")
        return 1
    for hit in hits:
        sys.stderr.write(f"key-shaped literal: {hit}\n")
    sys.stdout.write(f"keyshaped-literals: {read} files read, {len(hits)} hit(s)\n")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
