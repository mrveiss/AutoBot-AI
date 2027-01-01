# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Switching a source to its new code collection, and removing the ones nothing reads (#24434).

What code may remove, and only this: a generation of ONE source, named by ``generation_name``, that is neither
live nor the one just replaced, by a run that holds that source's claim; and every generation of a source a person
has just deleted. The old shared collection goes only through an approved proposal (#17038).
"""

import asyncio
from typing import Any

from autobot_shared.coordination.collection_lease import delete_lease
from autobot_shared.logging_manager import get_logger
from autobot_shared.runtime_data_paths import chromadb_data_dir
from knowledge.code_generations import (
    LEGACY_COLLECTION,
    POINTER_TYPE,
    RUNS_COLLECTION,
    is_nameable,
    live_generations,
    parse_generation_name,
    pointer_id,
    pointer_of,
    run_generation,
)
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages

from .index_dedup import source_key
from .index_fence import IndexLeaseLost, bound_run, fenced_write

logger = get_logger(__name__)


async def index_client() -> Any:
    """The async client of the store the code index lives in."""
    from knowledge.backends import get_async_default_client  # noqa: PLC0415 - as storage.py, patched there by tests

    return await get_async_default_client(
        db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False
    )


async def _listed_code_names(client: Any) -> list[str]:
    return [getattr(c, "name", c) for c in await client.list_collections()]


async def switch_to_run_generation(source_id: str | None) -> bool:
    """Make the generation this run wrote the live one, then remove the source's superseded ones.

    False, and nothing changes, for a run that wrote none (incremental mode). The pointer write is fenced: a run
    that lost its claim raises instead of switching.
    """
    name = run_generation(source_id)
    if name is None:
        return False
    client = await index_client()
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    replaced = pointer_of(await runs.get(ids=[pointer_id(source_id)], include=["metadatas"])).get("live", "")
    pointer = {"type": POINTER_TYPE, "owner_source": source_id, "live": name, "replaced": replaced}
    await fenced_write(
        lambda: runs.upsert(
            ids=[pointer_id(source_id)], documents=[f"Live code index of {source_id}"], metadatas=[pointer]
        )
    )
    await _remove_superseded(client, source_id, keep={name, replaced})
    from .legacy_removal import propose_legacy_removal_logged  # noqa: PLC0415 - it imports this module

    await propose_legacy_removal_logged()
    return True


def _holds_claim(source_id: str) -> bool:
    fence = bound_run()
    return fence is not None and fence.key == source_key(source_id, None)


async def _remove_superseded(client: Any, source_id: str, keep: set[str]) -> None:
    """Drop *source_id*'s generations outside *keep*: never live, or replaced a run ago. Never fails the run."""
    if not _holds_claim(source_id):
        return
    try:
        for name in await _listed_code_names(client):
            parsed = parse_generation_name(name)
            if parsed and parsed[0] == source_id and name not in keep:
                await fenced_write(lambda doomed=name: client.delete_collection(doomed))
                logger.info("Removed superseded code collection %s", name)
    except IndexLeaseLost:
        raise
    except Exception as exc:
        logger.warning("Superseded code collections of source %s not removed, the next run retries: %s", source_id, exc)


async def purge_source_generations(source_id: str) -> None:
    """A person deleted the source: its generations and pointer go with it. Raises when any of that fails."""
    if not is_nameable(source_id):
        return  # such an id never had a generation
    try:
        client = await index_client()
    except ModuleNotFoundError as exc:  # no index installed, as get_existing_code_collection_async reads it
        if exc.name != "chromadb":
            raise
        return
    for name in await _listed_code_names(client):
        parsed = parse_generation_name(name)
        if parsed and parsed[0] == source_id:
            await client.delete_collection(name)
    if (runs := await client.get_collection_or_none(RUNS_COLLECTION)) is not None:
        await runs.delete(ids=[pointer_id(source_id)])


async def sources_still_in_legacy(client: Any) -> set[str]:
    """Registered sources the old collection holds rows of and that have no generation yet."""
    from .source_storage import get_source  # noqa: PLC0415

    legacy = await client.get_collection_or_none(LEGACY_COLLECTION)
    if legacy is None:
        return set()
    pages = iter_collection_pages(legacy.get, page_size=METADATA_PAGE_SIZE, include=["metadatas"])
    held = {(m or {}).get("source_id") async for page in pages for m in page.get("metadatas") or []}
    waiting = held - {None, ""} - set(await live_generations(client))
    return {source_id for source_id in waiting if await get_source(source_id) is not None}


async def _copy_run_records(client: Any, legacy: Any) -> None:
    """Copy every run record the runs collection does not hold yet."""
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    pages = iter_collection_pages(
        legacy.get, page_size=METADATA_PAGE_SIZE, where={"type": "run_status"}, include=["metadatas", "documents"]
    )
    async for page in pages:
        for row_id, meta, document in zip(page["ids"], page["metadatas"], page["documents"]):
            if not (await runs.get(ids=[row_id], include=["metadatas"]) or {}).get("metadatas"):
                await runs.upsert(ids=[row_id], documents=[document], metadatas=[meta])


def _drop_leased(raw_client: Any, name: str) -> None:
    """Delete under the collection's exclusive lease, so no write lands in it while it goes (#21945)."""
    with delete_lease(name) as lease:
        if not lease.still_held():
            raise RuntimeError("the delete lease lapsed; nothing deleted")
        raw_client.delete_collection(name=name)


async def remove_legacy_collection() -> bool:
    """Remove the old shared collection. Only the executor of an APPROVED proposal calls this (#17038).

    Re-checked at execution: a registered source still served from it is a refusal. False when it is already gone.
    """
    from knowledge.backends import get_default_client  # noqa: PLC0415

    client = await index_client()
    if waiting := await sources_still_in_legacy(client):
        raise RuntimeError(f"{len(waiting)} source(s) are still read from the old collection")
    legacy = await client.get_collection_or_none(LEGACY_COLLECTION)
    if legacy is None:
        return False
    await _copy_run_records(client, legacy)
    raw_client = get_default_client(db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False)
    await asyncio.to_thread(_drop_leased, raw_client, LEGACY_COLLECTION)
    return True
