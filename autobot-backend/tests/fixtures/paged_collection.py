# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Chroma collection fake that holds the paged ``get`` contract (#23426).

Production never issues a ``get`` over a whole collection without ``limit`` and ``offset``
(``utils/chroma_paging.py``).  A fake that returns one fixed dict whatever it is asked would pass
an unpaged caller and a paged one alike, so it proves nothing.  This one:

* refuses a ``where``/whole-collection read that carries no ``limit`` or ``offset`` (an ``ids=`` read is
  a point lookup and is exempt);
* slices the matching rows by ``offset``/``limit``, so a result larger than one page really is paged;
* records every call (``calls``) so a test can assert the page sequence;
* can raise on the Nth ``get`` (``fail_at_call``) to model a mid-scan failure.

``rows`` is a list of ``(id, metadata, document)``.  ``where`` matches flat equality, ``{"$eq": v}`` and
``{"$and": [...]}`` clauses over the metadata, unless ``filter_where=False`` (for a test whose old fake
ignored ``where`` and ``ids``).  ``is_async=True`` makes ``get``/``delete``/``update`` awaitable, like the async
collection wrappers.
"""

from __future__ import annotations

from typing import Any


def _matches(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_matches(meta, clause) for clause in where["$and"])
    for key, cond in where.items():
        want = cond["$eq"] if isinstance(cond, dict) and "$eq" in cond else cond
        if (meta or {}).get(key) != want:
            return False
    return True


class PagedCollection:
    """Sync paged-contract collection; ``is_async=True`` makes every method awaitable."""

    def __init__(self, rows=(), *, is_async: bool = False, fail_at_call: int | None = None, filter_where: bool = True):
        self.rows = list(rows)
        self.calls: list[dict] = []
        self.deleted: list[Any] = []
        self.updated: list[dict] = []
        self.fail_at_call = fail_at_call
        self.is_async = is_async
        self.filter_where = filter_where

    def _get(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        if "ids" not in kwargs:
            assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded read"
        if self.fail_at_call == len(self.calls):
            raise ConnectionError("Server disconnected")
        where = kwargs.get("where") if self.filter_where else None
        rows = [r for r in self.rows if _matches(r[1], where)]
        if "ids" in kwargs and self.filter_where:
            rows = [r for r in rows if r[0] in kwargs["ids"]]
        lo = kwargs.get("offset") or 0
        rows = rows[lo : lo + kwargs["limit"]] if kwargs.get("limit") is not None else rows[lo:]
        return self._shape(rows, kwargs.get("include"))

    @staticmethod
    def _shape(rows: list, include: list | None) -> dict:
        out: dict[str, Any] = {"ids": [r[0] for r in rows]}
        fields = ("documents", "metadatas") if include is None else include
        if "metadatas" in fields:
            out["metadatas"] = [r[1] for r in rows]
        if "documents" in fields:
            out["documents"] = [r[2] for r in rows]
        return out

    def _delete(self, ids=None, where=None) -> None:
        self.deleted.append(ids if ids is not None else where)
        gone = set(ids or []) | {r[0] for r in self.rows if where and _matches(r[1], where)}
        self.rows = [r for r in self.rows if r[0] not in gone]

    def _update(self, ids, metadatas=None, **_kw) -> None:
        self.updated.append({"ids": list(ids), "metadatas": metadatas})

    def __getattr__(self, name: str):
        if name not in ("get", "delete", "update"):
            raise AttributeError(name)
        sync = getattr(self, "_" + name)
        if not self.is_async:
            return sync

        async def _awaitable(*args, **kwargs):
            return sync(*args, **kwargs)

        return _awaitable

    def offsets(self) -> list[int]:
        """The ``offset`` of every paged read, in call order (point lookups by ``ids`` excluded)."""
        return [c["offset"] for c in self.calls if "ids" not in c]


def row(i: int, **meta) -> tuple:
    """One ``(id, metadata, document)`` row: id ``id{i}``, document ``doc{i}``, ``n`` set to ``i``."""
    return f"id{i}", {"n": i, **meta}, f"doc{i}"
