# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which registered code source a code-graph record belongs to (#21010).

The graph collection holds every source's nodes, edges and provenance. Before #21010 none of those
records said which source they came from, so ``/impact`` walked one merged graph in which the same
path-derived node id in two sources was a single node. This module is the one place that:

* stamps a record with the REGISTRY ``source_id`` (``SOURCE_KEY``);
* namespaces node ids per source (``scoped_module_path`` -- every id is built from it);
* builds the ``where`` filter every read goes through (``graph_where``);
* tells a scoped record from a legacy one (``is_scoped_record``).

An edge used to write ``source_id`` for the CALLER NODE's id -- a different concept under the registry's
name. That value is now ``caller_id`` (``CALLER_KEY``) and ``source_id`` always means the registry source.
"""

from typing import Any

from api.source_scope import require_source_id
from autobot_shared.code_graph import module_path_from_rel_path

#: The registry source a record belongs to. Same name as the analytics routes' ``source_id`` query parameter.
SOURCE_KEY = "source_id"
#: On an edge: the id of the calling node (what ``source_id`` meant on edges before #21010).
CALLER_KEY = "caller_id"
#: Separator between the source id and the dotted module path. ``require_source_id`` forbids it inside a source id.
NODE_NAMESPACE_SEP = ":"

_RECORD_TYPES = ("node", "edge", "graph_provenance")


def scoped_module_path(source_id: str, rel_path: str) -> str:
    """The module path every node id of *rel_path* is built from, namespaced by *source_id*.

    ``compute_node_id`` appends ``.name`` to it, so ``f"{source_id}:{module}"`` here makes every node id,
    parent id and resolver candidate id in that source carry the namespace from this single point.
    """
    namespace = require_source_id(source_id, "code-graph node id")
    return f"{namespace}{NODE_NAMESPACE_SEP}{module_path_from_rel_path(rel_path)}"


def graph_where(source_id: str, *clauses: dict[str, Any]) -> dict[str, Any]:
    """A collection ``where`` restricted to *source_id*'s records plus any extra *clauses*.

    The only way a graph read is built, so a read cannot forget the filter: legacy rows carry no
    ``source_id`` and therefore never match.
    """
    scope = {SOURCE_KEY: {"$eq": require_source_id(source_id, "code-graph read")}}
    # ChromaDB rejects an ``$and`` of fewer than two operands, so a bare scope is returned as it is.
    return {"$and": [scope, *clauses]} if clauses else scope


def is_scoped_record(meta: dict[str, Any] | None) -> bool:
    """True for a record written with a registry ``source_id`` (#21010); legacy rows are False.

    A legacy edge carries ``source_id`` too, holding its caller node id, so an edge is scoped only when it
    also carries ``caller_id``.
    """
    if not meta or not meta.get(SOURCE_KEY):
        return False
    return meta.get("record_type") != "edge" or bool(meta.get(CALLER_KEY))


def is_graph_record(meta: dict[str, Any] | None) -> bool:
    """True for a node, edge or provenance record of the graph (what the legacy cleanup may name)."""
    return bool(meta) and (meta.get("record_type") in _RECORD_TYPES or bool(meta.get("node_kind")))
