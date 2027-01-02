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
from typing import Any, NamedTuple

from api.source_scope import is_analysis_scope
from autobot_shared.async_compat import fire_and_forget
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
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages, iter_collection_pages_sync

from . import run_status
from .index_dedup import source_key
from .index_fence import bound_run, fenced_write

logger = get_logger(__name__)


async def index_client() -> Any:
    """The async client of the store the code index lives in."""
    from knowledge.backends import get_async_default_client  # noqa: PLC0415 - as storage.py, patched there by tests

    return await get_async_default_client(
        db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False
    )


async def _listed_code_names(client: Any) -> list[str]:
    return [getattr(c, "name", c) for c in await client.list_collections()]


async def _runs_and_pointer(client: Any, source_id: str) -> tuple[Any, dict]:
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    return runs, pointer_of(await runs.get(ids=[pointer_id(source_id)], include=["metadatas"]))


async def switch_to_run_generation(source_id: str | None) -> bool:
    """Make the generation this run wrote the live one. Removes nothing (``retire_superseded`` does, later).

    False, and nothing changes, for a run that wrote none (incremental mode). The pointer write is fenced: a run
    that lost its claim raises instead of switching.
    """
    name = run_generation(source_id)
    if name is None:
        return False
    runs, old = await _runs_and_pointer(await index_client(), source_id)
    fence = bound_run()
    pointer = {"type": POINTER_TYPE, "owner_source": source_id, "live": name, "replaced": old.get("live", "")}
    pointer["run_id"] = fence.task_id if fence else ""  # #24541: whose findings are shown
    await fenced_write(
        lambda: runs.upsert(
            ids=[pointer_id(source_id)], documents=[f"Live code index of {source_id}"], metadatas=[pointer]
        )
    )
    return True


async def retire_superseded(source_id: str | None) -> None:
    """After a switched run is recorded completed: remove the source's superseded generations, then propose.

    Never raises. The run is over, so neither a failure nor a lost claim here may change how it ended; the next
    run removes what is left.
    """
    name = run_generation(source_id)
    if name is None:
        return
    try:
        client = await index_client()
        _runs, pointer = await _runs_and_pointer(client, source_id)
        if pointer.get("live") == name:  # another run has not switched since
            await _remove_superseded(client, source_id, keep={name, pointer.get("replaced", "")})
    except Exception as exc:  # a lost claim (IndexLeaseLost) too
        logger.warning("Superseded code collections of source %s not removed, the next run retries: %s", source_id, exc)
    from .legacy_removal import propose_legacy_removal_logged  # noqa: PLC0415 - it imports this module

    await propose_legacy_removal_logged()


def _holds_claim(source_id: str) -> bool:
    fence = bound_run()
    return fence is not None and fence.key == source_key(source_id, None)


async def _remove_superseded(client: Any, source_id: str, keep: set[str]) -> None:
    """Drop *source_id*'s generations outside *keep*: never live, or replaced a run ago."""
    if not _holds_claim(source_id):
        return
    for name in await _listed_code_names(client):
        parsed = parse_generation_name(name)
        if parsed and parsed[0] == source_id and name not in keep:
            await fenced_write(lambda doomed=name: client.delete_collection(doomed))
            logger.info("Removed superseded code collection %s", name)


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


async def purge_if_source_deleted(source_id: str | None) -> None:
    """An index run ended: when a person deleted its source meanwhile, remove what the run wrote (#24541).

    The delete does not wait for a run, so its own purge can run before the run's last write. A failure is
    logged, not raised. A registry that cannot be read says nothing, and nothing is removed. The work is a
    task of its own: a caller cancelled while it waits leaves it running, and shutdown waits for it.
    """
    if not source_id or not is_nameable(source_id) or is_analysis_scope(source_id):
        return  # a folder analysis has no registered source to delete
    from .source_service import _CLEANUP_TASK_PREFIX  # noqa: PLC0415 - it imports this module

    task = fire_and_forget(_purge_when_gone(source_id), name=f"{_CLEANUP_TASK_PREFIX}run-{source_id}")
    await asyncio.shield(task)


async def _purge_when_gone(source_id: str) -> None:
    """Purge *source_id*'s index when the registry no longer holds the source."""
    from .source_service import _purge_source_index  # noqa: PLC0415 - it imports this module

    try:
        if not await run_status._source_exists(source_id):
            await _purge_source_index(source_id)
    except Exception as exc:
        logger.warning("Could not tell whether source %s still exists, nothing removed: %s", source_id, exc)


class LegacyHoldings(NamedTuple):
    """Whose rows the old collection holds."""

    ids: frozenset[str]  # every source id with a row in it
    registered: frozenset[str]  # registered sources still read from it: they block its removal
    folders: frozenset[str]  # ``root_path`` analyses with no generation: they go with it, once approved


def _source_ids(metadatas: list) -> set[str]:
    return {(m or {}).get("source_id") for m in metadatas} - {None, ""}


async def legacy_holdings(client: Any) -> LegacyHoldings:
    """Read what the old collection holds; all empty when there is no such collection."""
    from .source_storage import get_source  # noqa: PLC0415

    held: set[str] = set()
    if (legacy := await client.get_collection_or_none(LEGACY_COLLECTION)) is not None:
        pages = iter_collection_pages(legacy.get, page_size=METADATA_PAGE_SIZE, include=["metadatas"])
        async for page in pages:
            held |= _source_ids(page.get("metadatas") or [])
    unmoved = held - set(await live_generations(client))
    registered = {source_id for source_id in unmoved if await get_source(source_id) is not None}
    folders = {source_id for source_id in unmoved - registered if is_analysis_scope(source_id)}
    return LegacyHoldings(frozenset(held), frozenset(registered), frozenset(folders))


async def _copy_run_records(client: Any, legacy: Any) -> None:
    """Copy the run records the runs collection does not hold."""
    runs = await client.get_or_create_collection(name=RUNS_COLLECTION)
    pages = iter_collection_pages(
        legacy.get, page_size=METADATA_PAGE_SIZE, where={"type": "run_status"}, include=["metadatas", "documents"]
    )
    # #24541: a record removed between reading and adding its page would come back.
    async with run_status.RECORD_LOCK:
        async for page in pages:
            # ``add`` leaves an id that is already there alone, so a newer record is never overwritten.
            await runs.add(ids=page["ids"], documents=page["documents"], metadatas=page["metadatas"])


def _drop_legacy_leased(judged: frozenset[str]) -> None:
    """Delete the old collection under its exclusive lease, so no write lands in it meanwhile (#21945).

    Re-read under the lease: a row of a source that was not there when the removal was judged (an incremental
    first run) refuses it. Blocking, for a worker thread.
    """
    from knowledge.backends import get_default_client  # noqa: PLC0415

    client = get_default_client(db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False)
    with delete_lease(LEGACY_COLLECTION) as lease:
        legacy = client.get_collection(name=LEGACY_COLLECTION)
        pages = iter_collection_pages_sync(legacy.get, page_size=METADATA_PAGE_SIZE, include=["metadatas"])
        if any(_source_ids(page.get("metadatas") or []) - judged for page in pages):
            raise RuntimeError("the old collection was written to by another source meanwhile; nothing deleted")
        if not lease.still_held():
            raise RuntimeError("the delete lease lapsed; nothing deleted")
        client.delete_collection(name=LEGACY_COLLECTION)


async def remove_legacy_collection(approved_folders: int) -> bool:
    """Remove the old shared collection. Only the executor of an APPROVED proposal calls this (#17038).

    Refused while a registered source is still read from it, or when it holds more folder analyses than were
    approved. False when it is already gone.
    """
    client = await index_client()
    holdings = await legacy_holdings(client)
    if holdings.registered:
        raise RuntimeError(f"{len(holdings.registered)} source(s) are still read from the old collection")
    if len(holdings.folders) > approved_folders:
        raise RuntimeError(f"it holds {len(holdings.folders)} folder analyses, {approved_folders} were approved")
    legacy = await client.get_collection_or_none(LEGACY_COLLECTION)
    if legacy is None:
        return False
    await _copy_run_records(client, legacy)
    await asyncio.to_thread(_drop_legacy_leased, holdings.ids)
    return True
