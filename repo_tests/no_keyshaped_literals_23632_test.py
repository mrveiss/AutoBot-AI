# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No tracked file holds a key-shaped literal (#23632).

Credentials live in the secrets manager, so the tree holds no value a secret scanner would report,
example and test keys included. Build one at run time with ``autobot_shared.fake_credentials``.

There is no allow-list, and no baseline: any hit fails. The report names file, line and shape, never
the value.

What this cannot see, so a clean run is read correctly: files that are not UTF-8 text are skipped; a
shape not listed in ``SHAPES`` passes; so does a body shorter than its pattern asks (``sk-test123``),
and an AWS secret key that is neither assigned to a name saying so nor the documentation example.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared import fake_credentials as fake
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

#: A value is its provider prefix plus its body; a prefix alone, or a run-time concatenation, is not one.
SHAPES: dict[str, re.Pattern[str]] = {
    name: re.compile(pattern)
    for name, pattern in {
        "aws-access-key-id": r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])",
        "aws-secret-access-key": r"(?i:aws_?secret_?(?:access_?)?key)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+])",
        "aws-example-secret-key": "wJalr" + "XUtnFEMI|[A-Za-z0-9/+]{20,}EXAMPLE" + "KEY",
        "sk-api-key": r"(?<![A-Za-z0-9])sk-(?:[A-Za-z0-9]{20,}|(?:ant|proj|or|svcacct)-[A-Za-z0-9_-]{16,})",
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
        "jwt": r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}",
        "pem-private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----",
    }.items()
}


def _tracked(root: Path) -> list[str]:
    try:
        return tracked_paths(root)
    except EmptyEnumeration:
        return []


REACH = declare(
    "no-keyshaped-literals",
    discover=_tracked,
    min_fraction=0.99,
    what="tracked files",
)


def findings(text: str) -> list[tuple[int, str]]:
    """``(line, shape)`` for every key-shaped literal in *text*."""
    return sorted(
        (text.count("\n", 0, match.start()) + 1, name)
        for name, pattern in SHAPES.items()
        for match in pattern.finditer(text)
    )


def _scan(root: Path) -> tuple[int, list[str]]:
    read, hits = 0, []
    for rel in REACH.examined(root):
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue  # binary asset, a path deleted in the working tree, or a submodule link
        read += 1
        hits += [f"{rel}:{line} {shape}" for line, shape in findings(text)]
    return read, hits


def test_no_tracked_file_holds_a_key_shaped_literal() -> None:
    read, hits = _scan(repo_root())
    assert read > len(REACH.examined(repo_root())) * 0.9, f"only {read} files were readable as text"
    assert not hits, "key-shaped literal(s); build them with autobot_shared.fake_credentials:\n" + "\n".join(hits)


def _positive_controls() -> dict[str, str]:
    """One value per shape, assembled here so that this file holds none."""
    body = "a1B2c3D4" * 6
    return {
        "aws-access-key-id": fake.aws_access_key_id("ASIA"),
        "aws-secret-access-key": "aws_secret_access_key = " + '"' + body[:40] + '"',
        "aws-example-secret-key": fake.aws_secret_access_key(),
        "sk-api-key": fake.openai_api_key(),
        "stripe-key": "sk_" + "live_" + body[:24],
        "github-token": fake.github_token(),
        "gitlab-token": fake.gitlab_token(),
        "slack-token": fake.slack_bot_token(),
        "slack-webhook": "hooks.slack.com/" + "services/T0AB/B0CD/" + body[:24],
        "google-api-key": "AIza" + body[:35],
        "huggingface-token": "hf_" + body[:34],
        "npm-token": "npm_" + body[:36],
        "sendgrid-key": "SG." + body[:22] + "." + body[:43],
        "telegram-bot-token": "123456789:" + "AA" + body[:33],
        "jwt": fake.jwt_token(),
        "pem-private-key": fake.pem_marker(kind="RSA"),
    }


def test_a_short_github_token_is_still_a_finding() -> None:
    assert findings(fake.github_token(20)) == [(1, "github-token")]
    assert findings(fake.github_token(19)) == []


def test_every_shape_has_a_positive_control() -> None:
    assert set(_positive_controls()) == set(SHAPES)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_the_detector_fires(shape: str) -> None:
    assert (2, shape) in findings("first line\nvalue: " + _positive_controls()[shape] + "\n")


@pytest.mark.parametrize(
    "text",
    ['KEY = "sk-%s" % suffix', "AKIA<16 characters>", "xoxp-", "-----BEGIN CERTIFICATE-----", "task-" + "a" * 24],
)
def test_prefixes_and_run_time_construction_are_not_findings(text: str) -> None:
    assert findings(text) == []
