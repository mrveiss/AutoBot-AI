# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The suffix index answers as the id-by-id scan did, without reading every id (#22621)."""

from autobot_shared.code_graph import SuffixIndexedIds, resolve_call, resolve_callee_by_suffix

_IDS = {"a.mod.run", "b.mod.run", "c.mod.stop", "c.Klass.only", "bare"}
_NAMES = ("run", "stop", "only", "bare", "missing")


def _answers(ids):
    return {name: resolve_callee_by_suffix(name, ids) for name in _NAMES}


def test_the_index_answers_as_the_scan_does():
    assert _answers(SuffixIndexedIds(_IDS)) == _answers(set(_IDS))


def test_the_index_follows_adds_discards_and_set_operators():
    plain, indexed = set(_IDS), SuffixIndexedIds(_IDS)
    for ids in (plain, indexed):
        ids.add("d.mod.stop")
        ids.update(["d.mod.fresh"])
        ids -= {"b.mod.run", "c.Klass.only", "never.there"}

    assert indexed == plain
    assert _answers(indexed) == _answers(plain)
    assert _answers(indexed | {"e.mod.only"}) == _answers(plain | {"e.mod.only"})


def test_resolving_a_call_does_not_iterate_the_ids():
    class NoIteration(SuffixIndexedIds):
        def __iter__(self):
            raise AssertionError("every id was read to resolve one call")

    ids = NoIteration()
    ids.update(["pkg.mod.helper"])

    assert resolve_call("helper", "other.mod", None, ids).target_id == "pkg.mod.helper"
    assert resolve_call("absent", "other.mod", None, ids).candidate_count == 0
