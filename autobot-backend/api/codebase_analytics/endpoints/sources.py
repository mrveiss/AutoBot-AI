# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code source registry endpoints (#1133).

CRUD + sync + share for registered code sources.
Mount point: /api/analytics/codebase/sources (via router.py)
"""

import asyncio
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from api.knowledge_code_indexing import trigger_code_graph_index
from api.source_scope import CROSS_SOURCE_OPENAPI
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import scrubbed_git_env
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.security.safe_response import safe_error_reason
from autobot_shared.subprocess_reap import kill_and_reap
from security.secrets_store_errors import SecretsStoreUnavailable

from .. import source_service
from ..index_dedup import CONTENDED
from ..source_models import (
    CodeSource,
    CodeSourceCreateRequest,
    CodeSourceUpdateRequest,
    SourceShareRequest,
    SourceStatus,
    SourceSyncResponse,
)
from ..source_paths import CODE_SOURCES_BASE, holds_foreign_clone, make_clone_path
from ..source_storage import get_source, list_sources, save_source
from .shared import caller_owner_id

logger = get_logger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _resolve_token(credential_id: str) -> str | None:
    """Return the decrypted token value for a credential ID, or None."""
    try:
        from api.secrets import get_secrets_manager

        secret = await asyncio.to_thread(get_secrets_manager().get_secret, credential_id)
        return secret["value"] if secret else None
    except Exception as exc:
        # #14126: returning None sent the caller to _build_clone_url, which
        # then built a TOKEN-LESS url — a store fault silently downgraded an
        # authenticated clone to an anonymous one.
        logger.warning("Failed to resolve credential %s: %s", credential_id, describe_failure(exc))
        raise SecretsStoreUnavailable(f"credential {credential_id}") from exc


def _build_clone_url(repo: str, token: str | None) -> str:
    """Build a GitHub clone URL, injecting token if available."""
    if token:
        return f"https://{token}@github.com/{repo}"
    return f"https://github.com/{repo}"


_GIT_TIMEOUT_SECONDS = 120
_CREDENTIAL_URL_RE = re.compile(r"https?://[^@\s]+@", re.IGNORECASE)


def _sanitize_git_error(message: str) -> str:
    """Strip credential tokens from git error messages before storing (#3095)."""
    return _CREDENTIAL_URL_RE.sub("https://***@", message)


async def _run_git_clone(url: str, dest: str, branch: str) -> str:
    """Clone a repo shallowly. Returns stderr on failure (#3092: a 120s timeout guards large-repo/network hangs)."""
    proc = await asyncio.create_subprocess_exec(
        "git",
        "clone",
        "--depth=1",
        "--branch",
        branch,
        url,
        dest,
        stderr=asyncio.subprocess.PIPE,
        env=scrubbed_git_env(),
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        await kill_and_reap(proc, bounded=True)
        return f"git clone timed out after {_GIT_TIMEOUT_SECONDS}s"
    if proc.returncode != 0:
        return stderr.decode("utf-8", errors="replace")
    return ""


async def _run_git_pull(clone_path: str) -> str:
    """Pull latest changes in an existing clone. Returns stderr on failure (#3092: a 120s timeout guards hangs)."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", clone_path, "pull", "--ff-only", stderr=asyncio.subprocess.PIPE, env=scrubbed_git_env()
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        await kill_and_reap(proc, bounded=True)
        return f"git pull timed out after {_GIT_TIMEOUT_SECONDS}s"
    if proc.returncode != 0:
        return stderr.decode("utf-8", errors="replace")
    return ""


async def _do_sync(source: CodeSource) -> None:
    """Background task: clone/pull and update source status in Redis."""
    source.status = SourceStatus.SYNCING
    await save_source(source)

    try:
        clone_path = source.clone_path
        token = None
        if source.credential_id:
            token = await _resolve_token(source.credential_id)

        err = ""
        if source.source_type == "github" and source.repo:
            url = _build_clone_url(source.repo, token)
            clone_dir = Path(clone_path)
            if clone_dir.is_dir() and (clone_dir / ".git").is_dir():
                err = await _run_git_pull(clone_path)
            else:
                if clone_dir.is_dir():
                    try:
                        shutil.rmtree(clone_path)
                    except OSError as rmtree_exc:
                        # #17036: a swallowed failure here left a stale directory
                        # that the next clone attempt would silently write into.
                        logger.error("Failed to clear stale clone dir %s: %s", clone_path, rmtree_exc)
                        err = f"Could not clear existing clone directory: {safe_error_reason(rmtree_exc)}"
                if not err:
                    clone_dir.mkdir(parents=True, exist_ok=True)
                    err = await _run_git_clone(url, clone_path, source.branch)

        if err:
            source.status = SourceStatus.ERROR
            source.error_message = _sanitize_git_error(err)[:500]
        else:
            source.status = SourceStatus.READY
            source.last_synced = datetime.now(tz=timezone.utc).isoformat()
            source.error_message = None
            await _trigger_indexing(source)

    except Exception as exc:
        logger.error("Sync failed for source %s: %s", source.id, exc)
        source.status = SourceStatus.ERROR
        source.error_message = _sanitize_git_error(str(exc))[:500]

    await save_source(source)


def _create_sync_cleanup(task_id: str):
    """Done-callback for sync tasks: remove from _active_tasks, log errors (#1467)."""

    def _cleanup(t: asyncio.Task) -> None:
        from ..scanner import _active_tasks

        _active_tasks.pop(task_id, None)
        if t.cancelled():
            logger.info("Sync task %s was cancelled", task_id)
        elif exc := t.exception():
            logger.error("Sync task %s failed: %s", task_id, exc)
        else:
            logger.info("Sync task %s completed", task_id)

    return _cleanup


async def _start_or_queue_indexing(source: CodeSource) -> dict:
    """Start the indexing subprocess now, or queue it behind the running job (#1133).

    Goes through the one admission check, so a source already running or queued is
    neither started nor queued twice (#22435).
    """
    from .indexing import start_or_queue_index

    return await start_or_queue_index(source.id, source.clone_path, requested_by="sync")


async def _trigger_indexing(source: CodeSource) -> bool:
    """Queue an indexing job for the source's clone path (#1133).

    Runs _run_indexing_subprocess (#1180; avoids ChromaDB SIGSEGV), sets _current_indexing_task_id for /index/current.
    Returns False when admission did not resolve (it raised, or answered "contended": nothing started or
    queued), so a caller with a one-shot marker can clear it; ``already_running`` and ``queued`` are successes.
    """
    resolved = False
    try:
        resolved = (await _start_or_queue_indexing(source)).get("status") != CONTENDED
    except Exception as exc:
        logger.warning("Could not trigger indexing for %s: %s", source.id, exc)
    await trigger_code_graph_index(source.id, source.clone_path)
    return resolved


async def _caller_id(http_request: Request) -> str | None:
    """The identity a source's ``owner_id`` is compared with; None only for the internal service key (#12358)."""
    from auth_middleware import get_current_user  # noqa: PLC0415

    return caller_owner_id(await get_current_user(http_request))


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/sources", openapi_extra=CROSS_SOURCE_OPENAPI)
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_sources",
    error_code_prefix="CODEBASE",
)
async def list_code_sources(http_request: Request):
    """List the registered code sources the caller may access."""
    sources = await list_sources(await _caller_id(http_request))
    return JSONResponse({"sources": [s.model_dump() for s in sources]})


@router.post("/sources")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_source",
    error_code_prefix="CODEBASE",
)
async def create_code_source(request: CodeSourceCreateRequest, http_request: Request):
    """Register a new code source.

    Issue #12377: captures owner_id from the caller so HTTP-created sources
    are privately scoped like the LLC-created ones (source_service's
    create_github_source(owner_id=...), api/llc/sprints.py::attach_project_repo).
    Uses the same caller-identity derivation (caller_owner_id) that #12375's
    require_source_access dependency authorizes reads against, so create and
    read agree on what "owned by the caller" means.
    """
    owner_id = await _caller_id(http_request)

    if request.source_type == "github" and request.repo:
        source = await source_service.create_github_source(
            name=request.name,
            repo=request.repo,
            credential_id=request.credential_id,
            http_request=http_request,
            branch=request.branch,
            access=request.access,
            owner_id=owner_id,
            auto_sync=True,
        )
    else:
        await source_service.require_usable_source_credential(request.credential_id, http_request)
        source = CodeSource(
            name=request.name,
            source_type=request.source_type,
            repo=request.repo,
            branch=request.branch,
            credential_id=request.credential_id,
            access=request.access,
            owner_id=owner_id,
        )
        if source.source_type == "local" and source.repo:
            source.clone_path = source.repo
            if holds_foreign_clone(source):
                raise HTTPException(status_code=400, detail="This path cannot be registered as a local source")
        await save_source(source)
        logger.info("Created code source %s (%s)", source.id, source.name)
        await _auto_index_local_source(source)

    return JSONResponse(source.model_dump(), status_code=201)


async def _auto_index_local_source(source: CodeSource) -> None:
    """Trigger indexing immediately for a local source with a valid path (#12364).

    Issue #12364: GitHub sources already auto-index via ``create_github_source``
    (``auto_sync=True`` -> ``_do_sync`` -> ``_trigger_indexing``). Local sources
    had no equivalent -- registration alone never populated the index, leaving
    the indexed-store panels blank until someone manually called
    ``POST /sources/{id}/sync``. This closes that gap so the indexed path is
    populated as part of the normal registration flow, not a separate manual
    step. No-op for non-local sources or an unresolvable/missing clone path.
    """
    if source.source_type != "local" or not source.clone_path or not Path(source.clone_path).is_dir():
        return
    source.status = SourceStatus.READY
    source.last_synced = datetime.now(tz=timezone.utc).isoformat()
    await save_source(source)
    await _trigger_indexing(source)


@router.get("/sources/summary", openapi_extra=CROSS_SOURCE_OPENAPI)
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="batch_source_summary",
    error_code_prefix="CODEBASE",
)
async def get_all_source_summaries(http_request: Request):
    """Return summaries for every source the caller may access in one request (#1468).

    Replaces N+1 per-source /summary calls from the landing page.
    Registered before /sources/{source_id} to avoid the literal
    string "summary" being captured by the {source_id} path parameter (#2654, #3107).
    """
    sources = await list_sources(await _caller_id(http_request))
    results = await asyncio.gather(*[_build_summary(s) for s in sources])
    summaries = {r["source_id"]: r for r in results}
    return JSONResponse({"summaries": summaries})


@router.get("/sources/{source_id}")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_source",
    error_code_prefix="CODEBASE",
)
async def get_code_source(source_id: str):
    """Retrieve a code source by ID."""
    source = await get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    return JSONResponse(source.model_dump())


@router.put("/sources/{source_id}")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_source",
    error_code_prefix="CODEBASE",
)
async def update_code_source(source_id: str, request: CodeSourceUpdateRequest, http_request: Request):
    """Update an existing code source."""
    source = await get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    if request.credential_id not in (None, source.credential_id):  # an unchanged one stays editable (#24471)
        await source_service.require_usable_source_credential(request.credential_id, http_request)
    if request.name is not None:
        source.name = request.name
    if request.branch is not None:
        source.branch = request.branch
    if request.credential_id is not None:
        source.credential_id = request.credential_id
    if request.access is not None:
        source.access = request.access
    await save_source(source)
    return JSONResponse(source.model_dump())


@router.delete("/sources/{source_id}")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_source",
    error_code_prefix="CODEBASE",
)
async def delete_code_source(source_id: str):
    """Delete a code source and remove its clone directory + index if present."""
    from ..source_service import delete_source_and_cleanup  # noqa: PLC0415

    source = await get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    ok = await delete_source_and_cleanup(source_id, source=source)
    body = {"success": ok, "source_id": source_id}
    if not ok:
        # delete_source_and_cleanup() mutates `source` in place on a cleanup
        # failure (#17036) -- surface it instead of a bare 200/false.
        body["status"] = source.status.value
        body["error_message"] = source.error_message
    return JSONResponse(body)


@router.post("/sources/{source_id}/sync")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sync_source",
    error_code_prefix="CODEBASE",
)
async def sync_code_source(source_id: str):
    """Trigger an async clone/pull for a code source."""
    source = await get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    if source.source_type == "local":
        # Local sources skip git ops — validate path and trigger indexing
        if not source.clone_path or holds_foreign_clone(source) or not Path(source.clone_path).is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Local path not found: {source.clone_path}",
            )
        source.status = SourceStatus.READY
        source.last_synced = datetime.now(tz=timezone.utc).isoformat()
        await save_source(source)
        await _trigger_indexing(source)
        resp = SourceSyncResponse(
            source_id=source_id,
            task_id="local",
            status="started",
            message="Indexing triggered for local source.",
        )
        return JSONResponse(resp.model_dump())

    if not source.clone_path:
        source.clone_path = make_clone_path(source.id)
        await save_source(source)

    from ..scanner import _active_tasks

    task_id = str(uuid.uuid4())
    task = asyncio.create_task(_do_sync(source))
    _active_tasks[task_id] = task
    task.add_done_callback(_create_sync_cleanup(task_id))
    logger.info("Sync initiated for source %s (task %s)", source_id, task_id)
    resp = SourceSyncResponse(
        source_id=source_id,
        task_id=task_id,
        status="started",
        message="Sync started in background. Poll /sources/{id} for status.",
    )
    return JSONResponse(resp.model_dump())


@router.post("/sources/{source_id}/share")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="share_source",
    error_code_prefix="CODEBASE",
)
async def share_code_source(source_id: str, request: SourceShareRequest):
    """Update access control settings for a code source."""
    source = await get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    source.access = request.access
    source.shared_with = request.user_ids
    await save_source(source)
    logger.info("Updated sharing for source %s: %s", source_id, request.access)
    return JSONResponse(source.model_dump())


async def _get_last_indexed(source_id: str) -> str | None:
    """Read a source's last_indexed from its own stats doc (#1458, #1716); none means None (#20513)."""
    try:
        from ..storage import get_code_collection_async

        collection = await get_code_collection_async(source_id)
        if collection:
            stats_id = f"codebase_stats_{source_id}"
            results = await collection.get(
                ids=[stats_id],
                include=["metadatas"],
            )
            if results and results.get("metadatas"):
                return results["metadatas"][0].get("last_indexed")
    except Exception as exc:
        logger.warning(
            "Could not read last_indexed for %s: %s",
            source_id,
            exc,
        )
    return None


async def _get_last_commit(clone_path: str, repo: str | None, is_local: bool = False) -> dict | None:
    """Read latest git commit info from a clone dir (#1458) -- allows local paths outside CODE_SOURCES_BASE (#1756)."""
    clone = Path(clone_path)
    if not clone.is_dir():
        return None
    # Only enforce base-dir check for managed clones, not local sources
    if not is_local and not clone.resolve().is_relative_to(CODE_SOURCES_BASE):
        logger.warning("Clone path %s outside base directory", clone_path)
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(clone),
            "log",
            "-1",
            "--format=%H%n%h%n%s%n%aI",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=scrubbed_git_env(),
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0 or not stdout:
            return None
        lines = stdout.decode("utf-8").strip().split("\n")
        if len(lines) < 4:
            return None
        url = None
        if repo:
            url = f"https://github.com/{repo}/commit/{lines[0]}"
        return {
            "hash": lines[0],
            "short_hash": lines[1],
            "message": lines[2],
            "timestamp": lines[3],
            "url": url,
        }
    except Exception as exc:
        logger.warning(
            "Could not read last commit for %s: %s",
            clone_path,
            exc,
        )
        return None


async def _build_summary(source: CodeSource) -> dict:
    """Build summary dict for a single source (#1468)."""
    last_indexed = None
    last_commit = None
    if source.clone_path and not holds_foreign_clone(source):
        last_indexed = await _get_last_indexed(source.id)
        last_commit = await _get_last_commit(
            source.clone_path,
            source.repo,
            is_local=(source.source_type == "local"),
        )
    return {
        "source_id": source.id,
        "last_indexed": last_indexed,
        "last_commit": last_commit,
    }


@router.get("/sources/{source_id}/summary")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="source_summary",
    error_code_prefix="CODEBASE",
)
async def get_source_summary(source_id: str):
    """Return summary info for a source (#1458).

    Provides last_indexed and last_commit for landing page cards.
    """
    source = await get_source(source_id)
    if source is None:
        raise HTTPException(
            status_code=404,
            detail=f"Source {source_id} not found",
        )

    last_indexed = None
    last_commit = None
    if source.clone_path and not holds_foreign_clone(source):
        last_indexed = await _get_last_indexed(source_id)
        last_commit = await _get_last_commit(
            source.clone_path,
            source.repo,
            is_local=(source.source_type == "local"),
        )

    return JSONResponse(
        {
            "source_id": source_id,
            "last_indexed": last_indexed,
            "last_commit": last_commit,
        }
    )
