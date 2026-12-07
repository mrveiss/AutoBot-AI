# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``and_where`` is the one AND-combinator; a caller filter narrows quarantine, never replaces it (#18946)."""

from __future__ import annotations

from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER, with_quarantine
from knowledge.where_combine import and_where
from testkit.quarantined_kb_collection import seeded_quarantine_collection

A = {"a": 1}
B = {"b": 2}


def test_none_and_empty_clauses_are_dropped():
    assert and_where(None, {}) is None
    assert and_where() is None
    assert and_where(None, A, {}) == A


def test_single_clause_is_returned_unwrapped():
    assert and_where(A) == A


def test_two_clauses_are_anded():
    assert and_where(A, B) == {"$and": [A, B]}


def test_an_existing_and_is_flattened_not_nested():
    assert and_where({"$and": [A, B]}, {"c": 3}) == {"$and": [A, B, {"c": 3}]}
    assert and_where({"$and": [A]}, None) == A


def test_duplicate_clauses_are_dropped_keeping_first_occurrence_order():
    assert and_where(A, B, A) == {"$and": [A, B]}
    assert and_where({"$and": [A, B]}, B, A) == {"$and": [A, B]}
    assert and_where(A, A) == A


def test_distinct_clauses_are_all_kept():
    assert and_where(A, B, {"c": 3}, {"a": 2}) == {"$and": [A, B, {"c": 3}, {"a": 2}]}


def test_a_twice_applied_quarantine_is_one_filter():
    caller = {"category": "docs"}
    once = with_quarantine(caller)
    assert with_quarantine(once) == once
    assert and_where(once, *RESEARCH_QUARANTINE_FILTER["$and"]) == once
    assert with_quarantine(None) == RESEARCH_QUARANTINE_FILTER


def test_no_caller_filter_is_the_bare_quarantine_filter():
    assert with_quarantine(None) == RESEARCH_QUARANTINE_FILTER
    assert with_quarantine({}) == RESEARCH_QUARANTINE_FILTER


def _collection():
    return seeded_quarantine_collection("where_combine_18946_test")


def test_caller_filter_does_not_leak_a_quarantined_fact():
    assert set(_collection().get(where=with_quarantine({"category": "docs"}))["ids"]) == {"ok"}


def test_caller_filter_still_narrows():
    assert set(_collection().get(where=with_quarantine({"category": "other"}))["ids"]) == set()
