# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place a code-graph record is tied to its registry source (#21010)."""

import pytest

from services.knowledge.code_graph_scope import graph_where, is_graph_record, is_scoped_record, scoped_module_path


def test_the_module_path_is_namespaced_by_source_and_stays_dotted():
    assert scoped_module_path("src-a", "services/knowledge/code_indexer.py") == "src-a:services.knowledge.code_indexer"


def test_the_same_path_in_two_sources_gives_two_ids():
    assert scoped_module_path("src-a", "pkg/a.py") != scoped_module_path("src-b", "pkg/a.py")


@pytest.mark.parametrize("bad", ["", None, "*", "a:b", "a/b", "a?b"])
def test_a_missing_or_unsafe_source_builds_no_id_and_no_filter(bad):
    with pytest.raises(ValueError):
        scoped_module_path(bad, "a.py")
    with pytest.raises(ValueError):
        graph_where(bad)


def test_every_read_filter_carries_the_source_first():
    where = graph_where("src-a", {"record_type": {"$eq": "node"}})
    assert where == {"$and": [{"source_id": {"$eq": "src-a"}}, {"record_type": {"$eq": "node"}}]}


def test_a_bare_scope_is_not_wrapped_in_a_one_operand_and():
    """ChromaDB rejects an ``$and`` of fewer than two operands, so no extra clause means the scope itself."""
    assert graph_where("src-a") == {"source_id": {"$eq": "src-a"}}


def test_legacy_rows_are_not_scoped_and_scoped_rows_are():
    assert not is_scoped_record({"record_type": "node", "node_kind": "function"})
    assert not is_scoped_record({"record_type": "graph_provenance"})
    # a pre-scoping edge's source_id is its caller node id, not a registry source
    assert not is_scoped_record({"record_type": "edge", "source_id": "pkg.b.caller"})
    assert not is_scoped_record(None)
    assert is_scoped_record({"record_type": "node", "source_id": "src-a"})
    assert is_scoped_record({"record_type": "edge", "source_id": "src-a", "caller_id": "src-a:pkg.b.caller"})
    assert is_scoped_record({"record_type": "graph_provenance", "source_id": "src-a"})


def test_graph_records_are_recognised_by_type_or_by_the_pre_record_type_node_field():
    assert is_graph_record({"record_type": "edge"})
    assert is_graph_record({"node_kind": "function"})
    assert not is_graph_record({"record_type": "something_else"})
    assert not is_graph_record(None)
