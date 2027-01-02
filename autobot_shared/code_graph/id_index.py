# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A set of node ids that also answers "which ids end in this name" without reading every id (#22621).

The resolver asks that once per call it cannot resolve directly. Scanning a large graph's ids each time held
the caller's event loop for seconds per file.
"""

from collections.abc import Iterable, Iterator, MutableSet


def _last_component(node_id: str) -> str:
    return node_id.rsplit(".", 1)[-1]


class SuffixIndexedIds(MutableSet):
    """Node ids, indexed by their trailing dotted component as they are added and discarded."""

    def __init__(self, ids: Iterable[str] = ()) -> None:
        self._ids: set[str] = set()
        self._by_name: dict[str, set[str]] = {}
        self.update(ids)

    def __contains__(self, node_id: object) -> bool:
        return node_id in self._ids

    def __iter__(self) -> Iterator[str]:
        return iter(self._ids)

    def __len__(self) -> int:
        return len(self._ids)

    def add(self, node_id: str) -> None:
        self._ids.add(node_id)
        self._by_name.setdefault(_last_component(node_id), set()).add(node_id)

    def discard(self, node_id: str) -> None:
        if node_id not in self._ids:
            return
        self._ids.remove(node_id)
        name = _last_component(node_id)
        named = self._by_name[name]
        named.remove(node_id)
        if not named:
            del self._by_name[name]

    def update(self, ids: Iterable[str]) -> None:
        for node_id in ids:
            self.add(node_id)

    def named(self, name: str) -> "set[str]":
        """The ids whose trailing dotted component is *name*."""
        return self._by_name.get(name, set())
