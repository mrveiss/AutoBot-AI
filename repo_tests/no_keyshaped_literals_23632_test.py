# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No tracked file holds a key-shaped literal (#23632).

The detector and its stated blind spots are in ``pipeline-scripts/keyshaped_literals.py``; CI's
unfiltered pre-commit gate runs it too, so a docs-only change cannot skip it.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml
from keyshaped_literals import SHAPES, findings, scan
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared import fake_credentials as fake
from autobot_shared.secret_redaction import _JWT_RE
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths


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


def test_no_tracked_file_holds_a_key_shaped_literal() -> None:
    paths = REACH.examined(repo_root())
    read, hits = scan(repo_root(), paths)
    assert read > len(paths) * 0.9, f"only {read} files were readable as text"
    assert not hits, "key-shaped literal(s); build them with autobot_shared.fake_credentials:\n" + "\n".join(hits)


def test_the_jwt_shape_is_the_products_own() -> None:
    assert SHAPES["jwt"].pattern == _JWT_RE.pattern


@pytest.mark.parametrize("unit", ["A1b+/", "a1b2-", "eyJ0 ", "-eyJ", "-----BEGIN "])
def test_a_long_line_is_scanned_quickly(unit: str) -> None:
    line = (unit * (100_000 // len(unit) + 1))[:100_000]
    started = time.perf_counter()
    findings(line)
    assert time.perf_counter() - started < 1.0


def _workflow(name: str) -> dict:
    return yaml.safe_load((repo_root() / ".github/workflows" / name).read_text(encoding="utf-8"))["jobs"]


def test_the_unfiltered_precommit_gate_runs_the_detector() -> None:
    steps = _workflow("_gate-precommit.yml")["precommit-config"]["steps"]
    (step,) = [step for step in steps if "keyshaped_literals.py" in step.get("run", "")]
    assert "git ls-files -z | python3 pipeline-scripts/keyshaped_literals.py" in step["run"]
    assert "if" not in step and "continue-on-error" not in step
    assert steps[-1].get("id") == "done" and steps.index(step) < len(steps) - 1


def test_that_gate_is_unfiltered_and_required() -> None:
    jobs = _workflow("ci.yml")
    assert "run_security" not in jobs["run-precommit"]["if"] and "run_precommit" not in jobs["run-precommit"]["if"]
    assert jobs["run-precommit"]["uses"].endswith("_gate-precommit.yml")
    gate = jobs["verify-precommit-config"]
    assert gate["name"] == "verify-precommit-config" and "run-precommit" in gate["needs"]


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


def test_the_aws_example_key_is_a_finding_and_its_prefix_alone_is_not() -> None:
    assert findings("wJalr" + "XUtnFEMI") == []
    assert findings(fake.aws_secret_access_key()) == [(1, "aws-example-secret-key")]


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
