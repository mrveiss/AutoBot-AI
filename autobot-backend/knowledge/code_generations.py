# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which ChromaDB collection holds one source's code index (#24434).

ChromaDB only marks a deleted vector, so rewriting a source inside one shared collection left dead entries that
every later insert walked past. A full run now writes a NEW collection, its *generation*, and one pointer write
makes it the live one once the run has completed. A source with no pointer is still read from the old shared
collection. The pointers and the run records sit in a small collection that is never rebuilt: a run record is not
derived from the repository and cannot be recreated.

Nothing here removes anything.
"""

import re
import uuid
from contextvars import ContextVar
from typing import Any

from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages

#: The collection every source shared before generations, still read for a source that has none.
LEGACY_COLLECTION = "autobot_code"
#: Pointers and run records. Never rebuilt.
RUNS_COLLECTION = "autobot_code_runs"
CODE_COLLECTION_DESCRIPTION = "Codebase analytics: functions, classes, problems, duplicates"

#: A registered source id is a UUID; a ``root_path`` run is indexed under a ``root-`` scope id of its folder.
_SOURCE = r"root-[0-9a-f]{16}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_NAMEABLE = re.compile(_SOURCE)
_GENERATION = re.compile(rf"code_(?P<source>{_SOURCE})_g(?P<generation>[0-9a-f]{{8}})")
POINTER_TYPE = "live_generation"

#: The generation the current run is writing, as ``(source_id, collection name)``; None outside a full run.
_RUN_GENERATION: ContextVar[tuple[str, str] | None] = ContextVar("code_run_generation", default=None)


def is_nameable(source_id: str | None) -> bool:
    """Whether *source_id* can have generations of its own. Any other id only ever reads the old collection."""
    return bool(source_id and _NAMEABLE.fullmatch(source_id))


def generation_name(source_id: str | None, generation: str | None = None) -> str:
    """THE name of a generation of *source_id*; an id that cannot be named exactly is refused, never rewritten."""
    if not is_nameable(source_id):
        raise ValueError("refusing to name a code collection for a source id that is neither a UUID nor a root scope")
    return f"code_{source_id}_g{generation or uuid.uuid4().hex[:8]}"


def parse_generation_name(name: str) -> tuple[str, str] | None:
    """``(source_id, generation)`` of a generation's name, or None for any other collection."""
    match = _GENERATION.fullmatch(name)
    return (match["source"], match["generation"]) if match else None


def pointer_id(source_id: str) -> str:
    """Document id of the source's pointer in the runs collection."""
    return f"codebase_live_{source_id}"


def pointer_of(got: Any) -> dict:
    """The pointer record a ``get(ids=[pointer_id(...)])`` returned; empty when there is none."""
    metas = (got or {}).get("metadatas") or []
    return dict(metas[0]) if metas and metas[0] else {}


def set_run_generation(source_id: str, name: str) -> None:
    """From here on, this run reads and writes *name* for *source_id*."""
    _RUN_GENERATION.set((source_id, name))


def run_generation(source_id: str | None) -> str | None:
    """The generation this run is writing for *source_id*, or None."""
    current = _RUN_GENERATION.get()
    return current[1] if current and current[0] == source_id else None


def live_name_sync(client: Any, source_id: str | None) -> str | None:
    """The collection this caller uses for *source_id*: its run's, else the live one; None for the old collection."""
    if name := run_generation(source_id):
        return name
    if not is_nameable(source_id):
        return None
    runs = client.get_or_create_collection(name=RUNS_COLLECTION)
    return pointer_of(runs.get(ids=[pointer_id(source_id)], include=["metadatas"])).get("live")


async def live_name(client: Any, source_id: str | None) -> str | None:
    """:func:`live_name_sync` for the async client."""
    if name := run_generation(source_id):
        return name
    if not is_nameable(source_id):
        return None
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    return pointer_of(await runs.get(ids=[pointer_id(source_id)], include=["metadatas"])).get("live")


def open_code_collection_sync(client: Any, source_id: str | None) -> Any:
    """The collection holding *source_id*'s index. A live generation is opened, never created."""
    if name := live_name_sync(client, source_id):
        return client.get_collection(name=name)
    return client.get_or_create_collection(
        name=LEGACY_COLLECTION, metadata={"description": CODE_COLLECTION_DESCRIPTION}
    )


async def open_code_collection(client: Any, source_id: str | None) -> Any:
    """:func:`open_code_collection_sync` for the async client."""
    if name := await live_name(client, source_id):
        return await client.get_collection(name=name)
    return await client.get_or_create_collection(
        name=LEGACY_COLLECTION, metadata={"description": CODE_COLLECTION_DESCRIPTION}
    )


async def live_generations(client: Any) -> dict[str, str]:
    """``{source_id: live collection}`` of every source that has moved to generations."""
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    pages = iter_collection_pages(
        runs.get, page_size=METADATA_PAGE_SIZE, where={"type": POINTER_TYPE}, include=["metadatas"]
    )
    return {m["owner_source"]: m["live"] async for page in pages for m in page.get("metadatas") or []}


def _collection_gone() -> type[Exception]:
    """What a handle raises once its collection was removed: a client can still hold one (#24541)."""
    from chromadb.errors import NotFoundError  # noqa: PLC0415 - chromadb is imported lazily (#3016)

    return NotFoundError


class RunRecords:
    """The runs collection, as the writer of run records uses it. A record the old collection still holds is read
    from there until the run's next write puts it here: copied, never removed by code."""

    def __init__(self, runs: Any, client: Any) -> None:
        self._runs, self._client = runs, client

    async def _legacy(self) -> Any:
        return await self._client.get_collection_or_none(LEGACY_COLLECTION)

    async def get(self, ids: list, include: list) -> Any:
        got = await self._runs.get(ids=ids, include=include)
        if (got or {}).get("metadatas"):
            return got
        legacy = await self._legacy()
        if legacy is None:
            return got
        try:
            return await legacy.get(ids=ids, include=include)
        except _collection_gone():
            return got

    async def upsert(self, ids: list, documents: list, metadatas: list) -> None:
        await self._runs.upsert(ids=ids, documents=documents, metadatas=metadatas)

    async def delete(self, ids: list) -> None:
        """Both homes: only an approved cleanup calls this, and a copy left behind would bring the record back."""
        await self._runs.delete(ids=ids)
        if (legacy := await self._legacy()) is not None:
            try:
                await legacy.delete(ids=ids)
            except _collection_gone():
                return
