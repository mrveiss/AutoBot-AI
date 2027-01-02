# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed node blocks the callers it would change, without a second index of every node id (#22621)."""

from autobot_shared.code_graph import SuffixIndexedIds
from services.knowledge.code_graph_late_edges import blocked_by_failed_targets


def _pending(target):
    return [("caller", {"target_name": target, "module_path": "src:mod", "current_class": None}, None)]


def test_only_a_caller_of_a_failed_name_is_blocked_and_the_index_is_not_read_through():
    class NoIteration(SuffixIndexedIds):
        def __iter__(self):
            raise AssertionError("the whole index was read")

    known = NoIteration()
    known.update(["src:other.run", "src:other.stop"])
    pending = {"runs.py": _pending("run"), "stops.py": _pending("stop")}

    assert blocked_by_failed_targets(pending, known, {"src:third.run"}) == ["runs.py"]


def test_a_failed_id_that_changes_nothing_blocks_nobody():
    known = SuffixIndexedIds(["src:mod.run"])

    assert blocked_by_failed_targets({"runs.py": _pending("run")}, known, {"src:third.run"}) == []
