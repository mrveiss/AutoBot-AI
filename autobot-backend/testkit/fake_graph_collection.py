# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A read-only, in-memory stand-in for the persisted code-graph collection (#21327).

``conftest`` stubs the real ``chromadb`` package for the whole suite, so a test that wants real
query behaviour needs its own collection. This one filters ``ids`` and ``metadatas`` by ``where``
(equality, ``$eq`` and ``$and``) and by ``ids``, the shapes the graph readers issue. Any write
raises, so a test that runs a query path against it also proves that path never mutates the graph.
"""

from typing import Any

from services.knowledge.code_graph_provenance import provenance_id

LEGACY_PROVENANCE_ID = "code_graph::provenance"

#: Two registered sources whose files share paths: the same ``pkg/a.py`` is a different node in each (#21010).
SOURCE = "src-a"
OTHER_SOURCE = "src-b"

#: A full-length commit id the sample provenance record names.
DEFAULT_COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"  # pragma: allowlist secret


def nid(path_id: str, source_id: str = SOURCE) -> str:
    """The persisted node id of a module-path id in *source_id*: ``<source>:<module path>``."""
    return f"{source_id}:{path_id}"


def node(
    path_id: str, name: str, kind: str = "function", parent: str = "", path: str = "", source_id: str = SOURCE
) -> tuple[str, dict]:
    meta = {
        "source": "autobot_code",
        "record_type": "node",
        "source_id": source_id,
        "node_kind": kind,
        "node_name": name,
        "source_path": path or path_id.rsplit(".", 1)[0].replace(".", "/") + ".py",
        "line": "1",
        "parent": nid(parent, source_id) if parent else "",
    }
    return nid(path_id, source_id), meta


def edge(caller: str, target: str, target_name: str, source_id: str = SOURCE) -> tuple[str, dict]:
    caller_id = nid(caller, source_id)
    meta = {
        "source": "autobot_code",
        "record_type": "edge",
        "kind": "calls",
        "source_id": source_id,
        "caller_id": caller_id,
        "target_id": nid(target, source_id),
        "target_name": target_name,
        "resolved": True,
        "candidate_count": 1,
        "call_line": 3,
    }
    return f"edge::{caller_id}::{target_name}", meta


def provenance(commit: str = DEFAULT_COMMIT, source_id: str = SOURCE) -> tuple[str, dict]:
    return provenance_id(source_id), {
        "record_type": "graph_provenance",
        "source_id": source_id,
        "root_dir": "/srv/checkout/project",
        "indexed_at_commit": commit,
        "indexed_at": "2026-11-11T10:00:00+00:00",
    }


#: A small graph: ``pkg.b.caller`` calls ``pkg.a.target``, ``pkg.d.top`` calls ``pkg.b.caller``,
#: and ``helper`` is defined in two modules (an ambiguous bare name).
def sample_records(commit: str | None = DEFAULT_COMMIT, source_id: str = SOURCE) -> list[tuple[str, dict]]:
    s = source_id
    records = [
        node("pkg.a.target", "target", source_id=s),
        node("pkg.a.helper", "helper", source_id=s),
        node("pkg.b.helper", "helper", source_id=s),
        node("pkg.b.caller", "caller", source_id=s),
        node("pkg.d.top", "top", source_id=s),
        node("pkg.c.Widget", "Widget", kind="class", source_id=s),
        node("pkg.c.Widget.render", "render", kind="method", parent="pkg.c.Widget", source_id=s),
        edge("pkg.b.caller", "pkg.a.target", "target", source_id=s),
        edge("pkg.d.top", "pkg.b.caller", "caller", source_id=s),
    ]
    return records + ([provenance(commit, s)] if commit else [])


def legacy_records() -> list[tuple[str, dict]]:
    """Rows written before #21010: no ``source_id`` on nodes; an edge's ``source_id`` is its CALLER node id."""
    legacy_node = (
        "pkg.a.target",
        {
            "source": "autobot_code",
            "record_type": "node",
            "node_kind": "function",
            "node_name": "target",
            "source_path": "pkg/a.py",
            "line": "1",
            "parent": "",
        },
    )
    legacy_edge = (
        "edge::pkg.b.caller::target",
        {
            "source": "autobot_code",
            "record_type": "edge",
            "kind": "calls",
            "source_id": "pkg.b.caller",
            "target_id": "pkg.a.target",
            "target_name": "target",
            "resolved": True,
            "candidate_count": 1,
            "call_line": 3,
        },
    )
    legacy_provenance = (LEGACY_PROVENANCE_ID, {"record_type": "graph_provenance", "root_dir": "/srv/old"})
    return [legacy_node, legacy_edge, legacy_provenance]


#: Collection methods that mutate; touching one on the fake fails the test.
_WRITE_METHODS = frozenset({"add", "upsert", "update", "delete", "modify"})


def _matches(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_matches(meta, clause) for clause in where["$and"])
    return all(meta.get(key) == (cond["$eq"] if isinstance(cond, dict) else cond) for key, cond in where.items())


class FakeGraphCollection:
    """Records as ``(id, metadata)`` pairs; reads only."""

    def __init__(self, records: list[tuple[str, dict]] | None = None) -> None:
        self._records = list(sample_records() if records is None else records)
        self.reads = 0

    def count(self) -> int:
        return len(self._records)

    def get(
        self,
        ids: list[str] | None = None,
        where: dict | None = None,
        include: Any = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict:
        self.reads += 1
        hits = [(i, m) for i, m in self._records if (ids is None or i in ids) and _matches(m, where)]
        lo = offset or 0
        hits = hits[lo:] if limit is None else hits[lo : lo + limit]
        return {"ids": [i for i, _ in hits], "metadatas": [m for _, m in hits]}

    def __getattr__(self, name: str) -> Any:
        """Only reached for names the class does not define: a write method refuses, anything else is absent."""
        if name in _WRITE_METHODS:
            raise AssertionError("the code-graph read path attempted a write")
        raise AttributeError(name)
