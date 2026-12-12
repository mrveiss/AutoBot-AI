# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""End-to-end proof of the shared research-quarantine filter (#13009).

#12622 introduced the quarantine ``{"collection": {"$ne": ...}}`` filter at a
single call site (``async_chat_workflow.py::_execute_kb_search``). #13009
audited every other reachable, general-purpose ``kb.search()`` call site,
found several more with the same gap, and extracted the filter into this
module so it is defined exactly once.

This test proves the filter mechanism itself, the same way #13011's
``services/research/quarantine_boundary_test.py`` proved it for the
promotion gate: driving a real (non-mocked) ``InMemoryClient`` where-filter,
not a mock. Per-call-site tests (in each touched module's test file) prove
the filter is actually *passed* at each of the #13009 call sites; this test
proves that, once passed, it actually excludes/includes the right facts.
"""

from __future__ import annotations

import pytest

from autobot_shared.ssot_config import config
from knowledge.backends import InMemoryClient
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER


def _collection():
    """A real (non-mocked) in-memory vector-store collection."""
    return InMemoryClient().get_or_create_collection("quarantine_filter_test")


class TestResearchQuarantineFilter:
    """Real where-filter proof for the shared #13009 filter constant."""

    def test_filter_derives_from_config_not_hardcoded(self):
        """The filter must track the SSOT config constant (#12623), never a literal.

        #18820: it also carries the serving predicate's store-side trust clause.
        """
        assert RESEARCH_QUARANTINE_FILTER == {
            "$and": [
                {"collection": {"$ne": config.research_quarantine_collection}},
                {"verification_status": {"$ne": "rejected"}},
                {"superseded_pending": {"$ne": True}},
            ]
        }

    def test_superseded_pending_fact_is_absent_until_the_approval_is_rejected(self):
        """#22384: a fact whose removal awaits approval is withheld; rejecting the removal serves it again.

        Runs on ``InMemoryClient``, so it proves the filter's shape and the flag round-trip, not Chroma itself.
        Chroma's missing-key ``$ne`` behaviour rests on the precedent of the ``verification_status`` and
        ``collection`` ``$ne`` clauses already live in production.
        """
        from knowledge.serving import is_servable, not_superseded

        collection = _collection()
        collection.add(
            ids=["old-copy", "new-copy"],
            metadatas=[
                {"fact_id": "old-copy", "superseded_pending": True},
                {"fact_id": "new-copy"},
            ],
        )
        assert collection.get(where=RESEARCH_QUARANTINE_FILTER)["ids"] == ["new-copy"]
        assert not is_servable({"metadata": {"superseded_pending": True}})
        assert not not_superseded({"superseded_pending": "True"})
        assert collection.get(ids=["old-copy"])["ids"] == ["old-copy"]  # nothing deleted

        collection.update(ids=["old-copy"], metadatas=[{"fact_id": "old-copy", "superseded_pending": False}])

        assert sorted(collection.get(where=RESEARCH_QUARANTINE_FILTER)["ids"]) == ["new-copy", "old-copy"]
        assert is_servable({"metadata": {"superseded_pending": False}})

    def test_one_helper_writes_each_store_its_own_flag_type(self):
        """#22384: Chroma gets a real bool (``$ne True`` excludes it), Redis the string; both read as superseded."""
        from knowledge.serving import (
            STORE_CHROMA,
            STORE_REDIS,
            SUPERSEDED_FIELD,
            clear_superseded,
            is_superseded,
            mark_superseded,
        )

        assert mark_superseded(STORE_CHROMA) == {SUPERSEDED_FIELD: True}
        assert mark_superseded(STORE_REDIS) == {SUPERSEDED_FIELD: "True"}
        assert clear_superseded(STORE_CHROMA) == {SUPERSEDED_FIELD: False}
        assert clear_superseded(STORE_REDIS) == {SUPERSEDED_FIELD: "False"}
        for store in (STORE_CHROMA, STORE_REDIS):
            assert is_superseded(mark_superseded(store))
            assert not is_superseded(clear_superseded(store))
        with pytest.raises(ValueError):
            mark_superseded("sqlite")

        collection = _collection()
        collection.add(ids=["a"], metadatas=[{"fact_id": "a", **mark_superseded(STORE_CHROMA)}])
        assert collection.get(where=RESEARCH_QUARANTINE_FILTER)["ids"] == []

    def test_listing_drops_a_superseded_fact_unless_the_read_opts_out(self):
        """#22384: ``fact_stream._eligible`` (get_all_facts, essential story) applies the same check."""
        from knowledge.fact_stream import _eligible

        rows = [{"superseded_pending": True}, {}]

        def process(key, row, _collection):
            return {"id": key, "metadata": row}

        assert [f["id"] for f in _eligible(["a", "b"], rows, process, None, False)] == ["b"]
        assert [f["id"] for f in _eligible(["a", "b"], rows, process, None, True)] == ["a", "b"]

    def test_quarantined_fact_is_excluded(self):
        collection = _collection()
        collection.add(
            ids=["quarantined-fact"],
            metadatas=[{"collection": config.research_quarantine_collection, "fact_id": "quarantined-fact"}],
        )

        visible = collection.get(where=RESEARCH_QUARANTINE_FILTER)

        assert "quarantined-fact" not in visible["ids"]

    def test_promoted_fact_is_included(self):
        collection = _collection()
        collection.add(
            ids=["promoted-fact"],
            metadatas=[{"collection": config.research_quarantine_collection, "fact_id": "promoted-fact"}],
        )
        before = collection.get(where=RESEARCH_QUARANTINE_FILTER)
        assert "promoted-fact" not in before["ids"]

        collection.update(ids=["promoted-fact"], metadatas=[{"collection": "general", "fact_id": "promoted-fact"}])

        after = collection.get(where=RESEARCH_QUARANTINE_FILTER)
        assert "promoted-fact" in after["ids"]

    def test_legacy_fact_without_collection_field_stays_included(self):
        """Facts predating #12622 (no 'collection' key at all) must not be hidden."""
        collection = _collection()
        collection.add(ids=["legacy-fact"], metadatas=[{"fact_id": "legacy-fact"}])

        visible = collection.get(where=RESEARCH_QUARANTINE_FILTER)

        assert "legacy-fact" in visible["ids"]


class TestGroundingFilterTrustClause:
    """#18820: the shared grounding filter never lets a rejected fact through the store.

    Unverified and pending_review facts keep today's behaviour -- served -- until the
    open #18077 decision is made; these tests pin that, so flipping it is a visible change.
    """

    @staticmethod
    def _visible(status):
        collection = _collection()
        metadata = {"fact_id": "f"} if status is None else {"fact_id": "f", "verification_status": status}
        collection.add(ids=["f"], metadatas=[metadata])
        return "f" in collection.get(where=RESEARCH_QUARANTINE_FILTER)["ids"]

    def test_a_rejected_fact_is_excluded(self):
        assert self._visible("rejected") is False

    def test_a_verified_fact_is_included(self):
        """Positive control for the rejected case."""
        assert self._visible("verified") is True

    def test_unverified_and_pending_review_are_unchanged_until_18077(self):
        assert self._visible("unverified") is True
        assert self._visible("pending_review") is True

    def test_a_fact_with_no_verification_status_stays_included(self):
        """Legacy facts predate the field; the clause must not hide them."""
        assert self._visible(None) is True

    def test_a_rejected_fact_outside_quarantine_is_still_excluded(self):
        collection = _collection()
        collection.add(ids=["f"], metadatas=[{"collection": "general", "verification_status": "rejected"}])
        assert "f" not in collection.get(where=RESEARCH_QUARANTINE_FILTER)["ids"]
