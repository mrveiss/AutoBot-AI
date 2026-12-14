# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""PR python-suite shards queue in 4 lanes, FIFO within a lane (#16320, owner decision 2026-12-06).

GitHub expressions have no ``%``, so the ``changes`` job computes the lane with shell arithmetic and the
shard's concurrency group reads it from ``needs``. Pushes and merge groups keep the unlaned ref key.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root


def _ci() -> dict:
    return yaml.safe_load((repo_root() / ".github/workflows/ci.yml").read_text(encoding="utf-8"))


def test_the_changes_job_computes_the_lane_mod_four() -> None:
    changes = _ci()["jobs"]["changes"]
    assert changes["outputs"]["pr_lane"] == "${{ steps.lane.outputs.lane }}"
    step = next(s for s in changes["steps"] if s.get("id") == "lane")
    assert "% 4" in step["run"] and "GITHUB_OUTPUT" in step["run"]


def test_a_pr_shard_group_carries_the_lane_and_main_keeps_the_ref_key() -> None:
    shard = _ci()["jobs"]["python-shard"]
    group = " ".join(str(shard["concurrency"]["group"]).split())
    assert "inputs.pr_number != ''" in group
    assert "format('python-suite-shard-{0}-lane-{1}', matrix.shard, needs.changes.outputs.pr_lane)" in group
    assert "format('python-suite-shard-{0}-{1}', matrix.shard, github.ref)" in group
    assert "changes" in shard["needs"]
    assert shard["concurrency"]["queue"] == "max" and shard["concurrency"]["cancel-in-progress"] is False
