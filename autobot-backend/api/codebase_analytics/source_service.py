# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Service-layer helpers for CodeSource create/delete so non-HTTP callers
(the LLC project layer, #11129) can reuse the same logic as the sources API."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import HTTPException, Request

from autobot_shared.async_compat import fire_and_forget, pending_background_tasks
from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import SecretType
from security.secrets_store_reader import secret_log_ref
from utils.chroma_shared_read import drop_kept_rows
from utils.last_analysis_results import forget_source

from .source_models import CodeSource, SourceAccess, SourceStatus, SourceType
from .source_paths import make_clone_path
from .source_storage import save_source

logger = get_logger(__name__)

# How long a deleted source's graph purge may take before it is abandoned and proposed for removal instead.
SOURCE_GRAPH_PURGE_TIMEOUT_SECONDS = env_float("AUTOBOT_SOURCE_GRAPH_PURGE_TIMEOUT_SECONDS", 20.0)
# How long shutdown waits for deleted sources' cleanups still running. The lifespan shutdown starts only after
# uvicorn's graceful wait (30 s default), which already waits for an in-flight DELETE and so for its cleanup; what
# the unit's TimeoutStopSec (45 s default) leaves is shared by this wait and every other shutdown step: keep it short.
SOURCE_CLEANUP_DRAIN_TIMEOUT_SECONDS = env_float("AUTOBOT_SOURCE_CLEANUP_DRAIN_TIMEOUT_SECONDS", 5.0)
_CLEANUP_TASK_PREFIX = "source-delete-cleanup-"

# One refusal for every credential a source may not store: the answer does not say which rule it was (#24471).
SOURCE_CREDENTIAL_REFUSED_CODE = "source_credential_refused"
_SOURCE_CREDENTIAL_REFUSED_MESSAGE = "The selected credential cannot be used for this source."
_CLONE_CREDENTIAL_TYPES = frozenset({SecretType.TOKEN.value, SecretType.API_KEY.value})


async def require_usable_source_credential(credential_id: str | None, http_request: Request) -> None:
    """A repository's credential is checked before it is stored on a code source (#24471).

    The caller must pass the rule of the secrets read routes (``check_admin_permission``, then the store's own
    chat-scope refusal), and the entry must be a token or an API key in the store a sync reads. No credential, no check.
    """
    if not credential_id:
        return
    reason = await _source_credential_refusal(credential_id, http_request)
    if reason is None:
        return
    logger.warning("Refused a source credential (ref: %s): %s", secret_log_ref(credential_id), reason)
    detail = {"code": SOURCE_CREDENTIAL_REFUSED_CODE, "message": _SOURCE_CREDENTIAL_REFUSED_MESSAGE}
    raise HTTPException(status_code=400, detail=detail)


async def _source_credential_refusal(credential_id: str, http_request: Request) -> str | None:
    """Why *credential_id* is refused, for the server log only; None when it may be stored."""
    from api.secrets import secrets_manager  # noqa: PLC0415
    from auth_middleware import check_admin_permission  # noqa: PLC0415

    try:
        await check_admin_permission(http_request)  # first: a refused caller learns nothing from a lookup
        secret = await asyncio.to_thread(secrets_manager.get_secret, credential_id)
    except HTTPException as exc:
        if exc.status_code not in (401, 403):
            raise
        return "the caller may not read secrets"
    except PermissionError:
        return "the store refused the read (chat-scoped entry)"
    if secret is None:
        return "no such entry"
    if secret.get("type") not in _CLONE_CREDENTIAL_TYPES:
        return "the entry is not a token or an API key"
    return None


async def delete_source_and_cleanup(source_id: str, source: CodeSource | None = None) -> bool:
    """Delete a CodeSource: its own managed clone dir, its
    ChromaDB documents, and its Redis record. Idempotent; returns False on a
    cleanup failure (#17036) as well as a missing source, so a caller cannot
    tell those apart from the return value alone -- both mean "not deleted"
    exactly as intended.

    A failed clone removal or index purge is reported, never swallowed (#17036, #22642):
    the record is marked ``CLEANUP_FAILED`` with the error rather than deleted while the
    directory or the documents survive, so the orphan is visible instead of silent.

    Callers that already loaded the record (e.g. the DELETE handler's 404 check) may
    pass ``source`` to avoid a redundant Redis read."""
    from .source_storage import delete_source, get_source  # noqa: PLC0415

    if source is None:
        source = await get_source(source_id)
    if source is None:
        return False
    if not await _remove_clone_dir(source_id, source):
        await _mark_cleanup_failed(source, "Clone directory removal failed; see server logs for the reason.")
        return False
    if not await _purge_source_index(source_id):
        await _mark_cleanup_failed(source, "Search index removal failed; see server logs for the reason.")
        return False
    ok = await delete_source(source_id)
    logger.info("Deleted code source %s (clone+index+record)", source_id)
    if ok:  # the graph goes only once the source is confirmed gone: a failed delete keeps a registered source whole
        # Shielded: the source is gone, so a route deadline that cancels this request must not drop the cleanup.
        task = fire_and_forget(
            _clean_up_after_delete(source_id, source.name), name=f"{_CLEANUP_TASK_PREFIX}{source_id}"
        )
        await asyncio.shield(task)
    return ok


async def _remove_clone_dir(source_id: str, source: CodeSource) -> bool:
    """Remove the source's own managed clone directory, never another path; False when its removal failed.

    A local source's path is the user's directory, and a path to another source's clone is that source's (#12358).
    """
    import shutil  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from .source_paths import owns_clone_dir  # noqa: PLC0415

    if not source.clone_path or not Path(source.clone_path).exists():
        return True
    if not owns_clone_dir(source):
        return True
    try:
        shutil.rmtree(source.clone_path)
    except OSError as exc:
        # The full exception (path included) is server-side only, keyed by source_id.
        logger.error("Failed to remove clone dir %s for source %s: %s", source.clone_path, source_id, exc)
        return False
    return True


async def _mark_cleanup_failed(source: CodeSource, message: str) -> None:
    """Keep the record, marked ``CLEANUP_FAILED`` with *message*.

    error_message is stored on the record and echoed verbatim by both the DELETE response and a
    later GET, so *message* must be a fixed string, never derived from the exception (#17036;
    CodeQL information-exposure review, #17133). The reason to act on is in the server log.
    """
    source.status = SourceStatus.CLEANUP_FAILED
    source.error_message = message
    await save_source(source)


async def drain_source_cleanups() -> None:
    """Wait, bounded, for the post-delete cleanups still running, so a restart does not drop them (#23514).

    Raises ``TimeoutError`` naming the ones still running, so shutdown records the step as incomplete.
    """
    pending = [task for task in pending_background_tasks() if task.get_name().startswith(_CLEANUP_TASK_PREFIX)]
    if not pending:
        return
    _, unfinished = await asyncio.wait(pending, timeout=SOURCE_CLEANUP_DRAIN_TIMEOUT_SECONDS)
    if unfinished:
        raise TimeoutError(f"unfinished source cleanups: {sorted(task.get_name() for task in unfinished)}")


async def _clean_up_after_delete(source_id: str, source_name: str) -> None:
    # #24541: again, now the record is gone: an index run may have written since the first purge.
    await _purge_source_index(source_id)
    await _purge_source_graph(source_id, source_name)
    await forget_source(source_id)  # #20491
    await _propose_run_record_removal(source_id, source_name)


async def _propose_run_record_removal(source_id: str, source_name: str) -> None:
    """Ask a human to approve removing the deleted source's run record (#21417, #17038); never removes it."""
    from services.source_run_record_cleanup_proposals import propose_run_record_removal_logged  # noqa: PLC0415

    await propose_run_record_removal_logged(source_id, source_name)


async def _purge_source_index(source_id: str) -> bool:
    """Delete the source's ChromaDB documents; never raises. False when they may survive (#22642).

    True also when there is nothing to purge: no index installed, or no code collection yet.
    """
    try:
        from .chromadb_storage import _delete_source_documents  # noqa: PLC0415
        from .storage import get_existing_code_collection_async  # noqa: PLC0415

        collection = await get_existing_code_collection_async()
        if collection is not None:
            await _delete_source_documents(collection, task_id="dispose", source_id=source_id)
        from .collection_retirement import purge_source_generations  # noqa: PLC0415

        await purge_source_generations(source_id)
        drop_kept_rows(source_id)  # #24627
    except Exception as exc:  # noqa: BLE001 — reported to the caller, which keeps the record
        logger.error("ChromaDB purge for source %s failed: %s", source_id, exc, exc_info=True)
        return False
    return True


async def _purge_source_graph(source_id: str, source_name: str = "") -> None:
    """Delete the source's code-graph records; the user's delete action is the approval (#23514).

    The source is going away whatever happens here, so a failure does not fail the delete. It is logged at error
    and the orphaned graph is PROPOSED for removal through the approval gates (#17038), never left as a log line.
    """
    try:
        await asyncio.wait_for(_delete_graph_records(source_id), timeout=SOURCE_GRAPH_PURGE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 — reported below, never swallowed; a timeout lands here too
        logger.error("Code-graph purge for source %s failed, its records remain: %r", source_id, exc)
        from services.source_code_graph_cleanup_proposals import propose_graph_removal_logged  # noqa: PLC0415

        await propose_graph_removal_logged(source_id, source_name)


async def _delete_graph_records(source_id: str) -> None:
    from services.knowledge.code_graph_prune import delete_stored_source_graph  # noqa: PLC0415

    from .index_fence import fenced_write  # noqa: PLC0415

    await delete_stored_source_graph(source_id, write=fenced_write)


async def create_github_source(
    *,
    name: str,
    repo: str,
    credential_id: str | None,
    http_request: Request,
    branch: str = "main",
    owner_id: str | None = None,
    access: SourceAccess = SourceAccess.PRIVATE,
    auto_sync: bool = True,
) -> CodeSource:
    """Create + persist a GitHub CodeSource and (optionally) kick off its sync.

    Extracted from endpoints/sources.py::create_code_source (#11129) so the
    LLC project layer can create a CodeSource without going through HTTP.
    *http_request* names the caller the credential is checked for (#24471).
    """
    await require_usable_source_credential(credential_id, http_request)
    source = CodeSource(
        name=name,
        source_type=SourceType.GITHUB,
        repo=repo,
        branch=branch,
        credential_id=credential_id,
        owner_id=owner_id,
        access=access,
    )
    source.clone_path = make_clone_path(source.id)
    await save_source(source)
    logger.info("Created github CodeSource %s for repo %s", source.id, repo)

    if auto_sync:
        # Import here to avoid a circular import with endpoints/sources.py.
        from .endpoints.sources import _create_sync_cleanup, _do_sync
        from .scanner import _active_tasks

        sync_task_id = str(uuid.uuid4())
        task = asyncio.create_task(_do_sync(source))
        _active_tasks[sync_task_id] = task
        task.add_done_callback(_create_sync_cleanup(sync_task_id))
        logger.info("Auto-sync started for new source %s (task %s)", source.id, sync_task_id)

    return source
