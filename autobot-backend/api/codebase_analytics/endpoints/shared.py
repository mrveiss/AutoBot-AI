# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared utilities and constants for codebase analytics endpoints
"""

import asyncio
import os
from pathlib import Path
from typing import Awaitable, Callable, Iterable, Mapping

from fastapi import HTTPException, Response, status
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocket

from autobot_shared.async_compat import fire_and_forget

# Issue #13470: ImportContext, STDLIB_MODULES, COMMON_THIRD_PARTY,
# INTERNAL_MODULE_PREFIXES and is_external_module moved to
# autobot_shared/code_graph/resolver.py, the module both this endpoint and
# services/knowledge/code_indexer.py import the resolver from. Re-exported
# here unchanged so existing importers (dependencies.py, import_tree.py,
# call_graph_resolution_test.py) do not need to change their import path.
from autobot_shared.code_graph import (
    COMMON_THIRD_PARTY,
    INTERNAL_MODULE_PREFIXES,
    STDLIB_MODULES,
    ImportContext,
    is_external_module,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.security.path_http import require_contained_relative_path
from autobot_shared.security.path_validator import (
    canonicalize_path,
    enters_code_sources,
    stays_in_root,
    validate_source_path,
)
from utils.chroma_shared_read import SharedRows
from utils.file_categorization import SKIP_DIRS

# Logger
logger = get_logger(__name__)

# Canonical skip dirs plus extras: virtualenv-style env dirs and archived code are not analysed.
EXCLUDED_DIRS = SKIP_DIRS | {".env", "archive", "env"}

# In-memory storage fallback
_in_memory_storage = {}

__all__ = [
    "COMMON_THIRD_PARTY",
    "EXCLUDED_DIRS",
    "INTERNAL_MODULE_PREFIXES",
    "STDLIB_MODULES",
    "ImportContext",
    "is_external_module",
    "authorize_source_access",
    "bind_root_to_source",
    "checked_files",
    "file_verdicts",
    "filter_problems_by_file_existence",
    "get_project_root",
    "refused_scan_path_message",
    "require_source_access",
    "resolve_git_repo_root",
    "resolve_scan_root",
    "resolve_source_root",
    "UnresolvedSourceError",
    "trigger_auto_index_if_unindexed",
]


def _escapes_root(path: str, scan_root: str) -> bool:
    """True only when ``path`` is inside ``scan_root`` at some point and its ``..`` lead OUT of it (#13602).

    The refusal is judged on the same form of the path as the check: as sent and as
    ``canonicalize_path`` returns it. A path that cannot be resolved counts as one.
    Reads the file system: not for the event loop.
    """
    try:
        return any(_climbs_out(form, scan_root) for form in (path, canonicalize_path(path)))
    except (OSError, ValueError):
        return True


def _climbs_out(path: str, scan_root: str) -> bool:
    """Judge one form of a path by its text and by where it points; a relative one starts at the root."""
    requested = Path(scan_root, path)
    points_out = not requested.resolve().is_relative_to(Path(scan_root).resolve())
    root = Path(os.path.normpath(scan_root)).parts
    at: list[str] = []
    entered = inside = False
    for part in requested.parts:
        if part != "..":
            at.append(part)
        elif len(at) > 1:
            at.pop()
        inside = tuple(at[: len(root)]) == root
        entered = entered or inside
    return entered and (not inside or (points_out and ".." in requested.parts))


def refused_scan_path_message(path: str, scan_root: str) -> str:
    """What to log for a refused analysis path (#13602); the caller sanitises it, as it can hold the path.

    A path that climbs out of the source's folder is a traversal attempt and is
    named. A path that is merely outside it is that, and is not named. The folder
    itself is never named.
    """
    if _escapes_root(path, scan_root):
        return f"Path traversal attempt blocked: {path}"
    return "Rejected a path outside the resolved scan root for this source"


async def resolve_source_root(source_id: "str | None") -> "Path | None":
    """Resolve the filesystem root for a given source ID.

    Issue #2760: Extracted from duplicated blocks in report.py and stats.py.
    Both endpoints contained identical 10-line blocks; this single helper
    replaces both.

    Args:
        source_id: The source identifier to look up, or None.

    Returns:
        Path to the source clone directory, or None when the source is unknown
        or has no clone. Raises ``RegistryUnavailable`` when the lookup itself
        failed -- not found and lookup failed are different facts (#17982).
    """
    if not source_id:
        return None
    from api.codebase_analytics.source_paths import holds_foreign_clone
    from api.codebase_analytics.source_storage import RegistryUnavailable, get_source

    try:
        source = await get_source(source_id)
    except RegistryUnavailable:
        logger.error("source lookup for %s failed: the registry is unavailable", source_id)
        raise
    except Exception as exc:
        # #17982: a lookup that THREW is not "no such source". This was
        # `except Exception: logger.debug(...)` followed by `return None`, so a
        # fault and an unknown id were the same observable and a refused scan
        # asserted the id was unknown. Surfaced as the registry fault it is.
        logger.error("source lookup for %s failed: %s", source_id, exc, exc_info=True)
        raise RegistryUnavailable(f"source lookup for {source_id!r} failed") from exc
    if source and source.clone_path and not holds_foreign_clone(source):  # another source's clone is no checkout
        return Path(source.clone_path)
    return None


class UnresolvedSourceError(HTTPException):
    """A named ``source_id`` did not resolve to a checkout (#17758, #20513).

    One definition of the refusal AND of its HTTP mapping: this IS the 404, so a
    route that lets it propagate answers correctly and no route repeats a
    ``try/except`` to translate it. Background callers catch it by type.
    The detail never echoes the id (CWE-209).
    """

    MESSAGE = "This source has no checkout yet; index or clone it before running this analysis."

    def __init__(self, source_id: "str | None") -> None:
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, detail=self.MESSAGE)
        self.source_id = source_id


async def resolve_scan_root(source_id: "str | None") -> Path:
    """Resolve the filesystem root a source-scoped analytics scan must read.

    Issue #12330: Several filesystem-scanning analytics endpoints accepted a
    ``source_id`` "for API consistency" but ignored it, scanning AutoBot's own
    project root regardless of the selected code source -- cross-project data
    leakage. This resolves the requested source's clone path so scans are scoped
    to the caller's project.

    #20513: there is no "default source" and no AutoBot-tree fallback. A source
    that does not resolve to a clone (deleted, no ``clone_path``, no id at all)
    raises ``UnresolvedSourceError`` (404), because a result for AutoBot's own tree
    served under another project's name is the leak #12330 closed.

    Raises:
        UnresolvedSourceError: ``source_id`` is empty or has no checkout.
    """
    source_root = await resolve_source_root(source_id)
    # A clone_path whose directory is absent is no checkout: a scan of it would report an empty success.
    if source_root and source_root.is_dir():
        return source_root
    # #17758: whenever `resolve_source_root` returns None -- a deleted source, an
    # empty clone_path -- a background scan has no user to notice that the result
    # describes AutoBot's tree instead of theirs.
    raise UnresolvedSourceError(source_id)


def source_python_files(root: Path) -> list[Path]:
    """The ``*.py`` files of a scan root, for the live-walk panels. Blocking: call it in a thread.

    Left out: a directory in ``EXCLUDED_DIRS`` below the root (the root's own ancestry does not count, #13602)
    and a link that leads out of the root (#12358).
    """
    found = (f for f in root.rglob("*.py") if EXCLUDED_DIRS.isdisjoint(f.relative_to(root).parts))
    return [f for f in found if not f.is_symlink() or stays_in_root(f, root)]


async def scan_path_in_source(source_id: str, path: str | None) -> str:
    """The directory a ``/patterns/*`` scan reads: the source's root, or a sub-path of it (#20513).

    ``path`` is RELATIVE to the source root and is validated to stay inside it, so a
    client cannot point a scan at the server's own tree or any other directory. The
    old default was the AutoBot project root, whatever source the caller had selected.
    """
    root = await resolve_scan_root(source_id)
    if not path:
        return str(root)
    scan_path = require_contained_relative_path(path, root)
    if enters_code_sources(scan_path, root):
        raise UnresolvedSourceError(source_id)
    return str(scan_path)


async def confirm_scan_dir_in_source(source_id: str, scan_dir: str) -> str:
    """Re-check, at execution time, that a queued scan directory still lies inside its source (#20513).

    The route validated ``scan_dir`` when it queued the task; the worker runs later, and a
    path component may have been swapped for a link since. The worker therefore resolves the
    directory again, requires the real path to be inside the source's real root, and scans
    that real path, so a swap after this check cannot redirect which directory is read.

    Raises:
        UnresolvedSourceError: the source no longer has a checkout.
        ValueError: ``scan_dir`` now resolves outside the source.
    """
    root = (await resolve_scan_root(source_id)).resolve()
    real = Path(scan_dir).resolve()
    if (real != root and root not in real.parents) or enters_code_sources(real, root):
        raise ValueError("The scan directory is outside the authorised source.")
    return str(real)


def tag_source(response: Response, source_id: str) -> None:
    """Name the source a list or text result belongs to (#20513), where the body is not a dict."""
    response.headers["X-Source-Id"] = source_id


# Issue #12364: sources whose auto-index has already been fired this process
# lifetime, so a burst of concurrent panel requests against an unindexed
# source triggers exactly one background indexing job instead of a flood of
# duplicate ones queued behind each other.
_auto_index_inflight: set[str] = set()


async def _start_auto_index(source_id: str, source) -> None:
    """Trigger indexing; nothing started or queued means the next request retries."""
    from .sources import _trigger_indexing  # noqa: PLC0415

    if not await _trigger_indexing(source):
        _auto_index_inflight.discard(source_id)


async def trigger_auto_index_if_unindexed(source_id: "str | None") -> None:
    """Fire-and-forget background indexing for a source with no index yet.

    Issue #12364: The indexed store is the single source of truth for
    converged analytics panels, but a freshly-registered source (or one
    registered before auto-index-on-registration existed) has nothing in it
    until a job runs. Panels fall back to the live filesystem walk for that
    one request *and* call this helper so the index gets populated in the
    background -- the next request (and every panel sharing the index) is
    then served from ChromaDB without anyone running a manual step.

    No-op when source_id is falsy, already triggered this process lifetime,
    or the source cannot be resolved to a clone path.
    """
    if not source_id or source_id in _auto_index_inflight:
        return
    _auto_index_inflight.add(source_id)
    try:
        from api.codebase_analytics.source_paths import holds_foreign_clone  # noqa: PLC0415
        from api.codebase_analytics.source_storage import get_source  # noqa: PLC0415

        source = await get_source(source_id)
        if not source or not source.clone_path or holds_foreign_clone(source):
            return

        await _start_auto_index(source_id, source)
    except Exception as exc:
        _auto_index_inflight.discard(source_id)
        logger.debug("Auto-index trigger failed for %s: %s", source_id, exc)


# Sentinel ownership id for an authenticated, non-service caller whose token
# carries no derivable identity. It can never equal a real ``owner_id``, so
# ``_is_visible`` denies another owner's PRIVATE source while still allowing
# public/shared/unowned ones — i.e. fail-closed, rather than the see-all that a
# bare ``None`` would grant (#12375 review item c).
_NO_OWNER_ID = "\x00::codebase-analytics::no-owner::"


def caller_owner_id(user: "dict | None") -> "str | None":
    """Derive the caller's ownership identity from an auth user dict (#12358).

    Mirrors how ``owner_id`` is written when a source is created (see
    ``llc/api/sprints.py``): the user ``id``, falling back to the legacy
    ``user_id`` key.

    Only the internal service API key — which ``auth_middleware`` mints as
    ``{"service": True}`` with no id — is trusted for unscoped access (returns
    ``None`` → ``_is_visible`` see-all). Any *other* authenticated caller with no
    derivable id (e.g. an SLM-minted token carrying identity only in ``sub``)
    fails closed to ``_NO_OWNER_ID`` so admin role alone cannot expose another
    owner's PRIVATE source (#12375 review item c).
    """
    if not user:
        return None
    caller = str(user.get("id") or user.get("user_id") or "")
    if caller:
        return caller
    if user.get("service"):
        return None
    return _NO_OWNER_ID


def _registry_unavailable_503() -> HTTPException:
    """The one response for an unreadable source registry; the cause is already logged."""
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Code source registry unavailable")


async def authorize_source_access(source_id: "str | None", user: "dict | None", *, removal: bool = False) -> None:
    """Enforce that ``user`` may access the code source ``source_id`` (#12358).

    The codebase-analytics router is admin-gated, but an individual source can be
    PRIVATE to a specific owner; admin role alone must not expose one admin's
    private source to another. This reuses ``_is_visible`` — the same
    owner/shared/public model ``list_sources`` uses — so authorization stays
    consistent rather than inventing a parallel check.

    No-op when ``source_id`` is falsy (the scan then falls back to the caller's
    default source or the AutoBot project root). Raises 404 (never 403) on an
    unknown or unauthorized source so cross-tenant source existence is not
    disclosed, matching the repository's cross-tenant 404 convention.

    A record whose path is another source's checkout is no source to read either, since its index may hold
    that checkout's content (#12358). Its owner may still remove it: pass ``removal=True``.
    """
    if not source_id:
        return
    from api.codebase_analytics.source_paths import holds_foreign_clone
    from api.codebase_analytics.source_storage import RegistryUnavailable, _is_visible, get_source

    try:
        source = await get_source(source_id)
    except RegistryUnavailable:
        # A fault is not "no such source": answering 404 here told the caller the
        # id was unknown when the registry could not be read (#17982).
        raise _registry_unavailable_503() from None
    if (
        source is None
        or not _is_visible(source, caller_owner_id(user))
        or (not removal and holds_foreign_clone(source))
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Code source not found",
        )


async def bind_root_to_source(source_id: str, root_path: str | None) -> str:
    """The canonical index root: ``root_path`` if it is the source's checkout or inside it, else a 404 (#20402).

    Authorising ``source_id`` says nothing about ``root_path``; an indexer given any readable root would store
    that root's files under the authorised source's keys. A missing root defaults to the source's own.
    Containment is the canonical ``validate_path`` (symlinks, ``..``, null bytes, encoding); a refusal is the
    same 404 ``authorize_source_access`` gives, never a 403, so it does not reveal which roots exist.
    """
    from api.codebase_analytics.source_storage import RegistryUnavailable

    try:
        source_root = await resolve_source_root(source_id)
    except RegistryUnavailable:
        raise _registry_unavailable_503() from None
    refusal = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code source not found")
    if source_root is None or not source_root.is_dir():  # a deleted checkout is no checkout (as resolve_scan_root)
        raise refusal
    base = os.path.realpath(source_root)
    if not root_path:
        return base
    try:
        return str(validate_source_path(os.path.join(base, root_path), base))
    except ValueError:
        logger.warning("index root outside source %s refused", source_id)
        raise refusal from None


async def require_source_access(connection: HTTPConnection) -> None:
    """FastAPI dependency: authorize the request's ``source_id`` against the caller.

    Applied at the analytics router level (#12358) so every source-scoped
    endpoint enforces per-source ownership on top of the admin gate. Reads
    ``source_id`` from the path or query string; endpoints that take source_id
    in the request body (the index and pattern-analyze endpoints) authorize it
    inside their own handlers via ``authorize_source_access`` (#12375).
    """
    if isinstance(connection, WebSocket):
        # A socket cannot present the header credential this reads (it travels as the bearer subprotocol), so
        # it authenticates in `open_authenticated_ws` and authorizes its own source there, via `allow`.
        return
    from auth_middleware import get_current_user  # noqa: PLC0415

    user = await get_current_user(connection)
    source_id = connection.path_params.get("source_id") or connection.query_params.get("source_id")
    await authorize_source_access(source_id, user, removal=getattr(connection, "method", "") == "DELETE")


# Project root helper
def get_project_root() -> Path:
    """
    Get the project root directory via the canonical resolver (#18101).

    Returns:
        Path: Project root directory
    """
    return project_root()


def resolve_git_repo_root() -> str:
    """
    Resolve the real git repository root robustly for dev and deployed layouts.

    Issue #10730: In the deployed layout autobot-backend is a standalone rsync
    dir under /opt/autobot, so the project root is /opt/autobot which is
    NOT a git repo.  The actual repository lives in the sibling code_source dir.

    Strategy (first match wins):
    1. Walk up from this file looking for a directory containing `.git`.
    2. If no git repo found walking up, look for a sibling/child ``code_source``
       directory that itself contains ``.git`` (deployed layout).
    3. Fall back to the canonical project root so dev checkouts keep working unchanged (#18101).

    Returns:
        str: Absolute path to the resolved project root.
    """
    current = Path(__file__).resolve()

    # Walk up the directory tree looking for a .git entry
    for parent in current.parents:
        if (parent / ".git").exists():
            logger.debug("resolve_git_repo_root: found git root via walk-up: %s", parent)
            return str(parent)

    # No .git found walking up — check for deployed-layout sibling code_source
    # The walk exhausted all parents; the last ``parent`` is the filesystem root.
    # Re-anchor from the canonical project root and look around it.
    candidate = project_root()
    for probe in (
        candidate / "code_source",  # /opt/autobot/code_source
        candidate.parent / "code_source",  # one level higher, just in case
    ):
        if (probe / ".git").exists():
            logger.debug("resolve_git_repo_root: found git root via code_source probe: %s", probe)
            return str(probe)

    # Final fallback: the project root itself (works in dev checkout)
    logger.debug("resolve_git_repo_root: falling back to the project root: %s", candidate)
    return str(candidate)


def _file_in_source(file_path: str, base: Path, real_base: Path) -> bool:
    """Whether ``file_path`` names something that exists inside the source, links followed."""
    full_path = (base / file_path).resolve()
    if not full_path.is_relative_to(real_base):
        logger.debug("Path outside the source root: %s (resolved: %s)", file_path, full_path)
        return False
    if not full_path.exists():
        logger.debug("No file at path: %s (resolved: %s)", file_path, full_path)
        return False
    return True


def file_verdicts(rows: "Iterable[Mapping]", root_path: "Path | str | None" = None) -> dict[str, bool]:
    """Each distinct ``file_path`` of ``rows``, looked up once, the base resolved once (#24627)."""
    base = Path(root_path) if root_path else Path(resolve_git_repo_root())
    real_base = base.resolve()
    paths = {row.get("file_path", "") for row in rows}
    return {path: _file_in_source(path, base, real_base) for path in paths if path}


async def checked_files(rows: SharedRows, root_path: Path) -> dict[str, bool]:
    """:func:`file_verdicts` for a shared read: its callers look the files up once between them."""
    return await rows.once(("files", str(root_path)), _verdicts_of_read, root_path)


def _verdicts_of_read(rows: SharedRows, root_path: Path) -> dict[str, bool]:
    return file_verdicts(rows.get("metadatas", ()), root_path)


def filter_problems_by_file_existence(
    problems: list[dict],
    root_path: "Path | str | None" = None,
    verdicts: "Mapping[str, bool] | None" = None,
) -> list[dict]:
    """
    Filter LLM-indexed problems to only those whose file_path exists on disk.

    Issue #2724: The analytics problems scanner can produce findings that
    reference file paths that do not exist in the indexed repository (hallucinated
    paths from LLM analysis).  This validator resolves each relative file_path
    against root_path and drops any finding whose path cannot be confirmed on
    disk.  Validated findings receive ``file_verified: True`` so callers can
    distinguish them from raw, unvalidated data.

    Args:
        problems: List of problem dicts as returned by ChromaDB queries.
                  Each dict may contain a ``file_path`` key with a relative
                  path string.
        root_path: Absolute base directory to resolve relative paths against.
                   Defaults to the project root when None or empty.
        verdicts: ``file_verdicts`` already worked out for these paths; else
                  they are looked up here.

    Returns:
        Filtered list containing only problems whose file_path exists.
        Each retained problem gains ``file_verified: True``.
    """
    if not problems:
        return problems

    if verdicts is None:
        verdicts = file_verdicts(problems, root_path)

    validated: list[dict] = []
    dropped = 0

    for problem in problems:
        fp = problem.get("file_path", "")
        if not fp:
            # No file_path — keep as-is (cannot validate)
            validated.append({**problem, "file_verified": False})
        elif verdicts[fp]:
            validated.append({**problem, "file_verified": True})
        else:
            dropped += 1

    if dropped:
        logger.info(
            "File path validation: dropped %d/%d problems with non-existent paths (#2724)",
            dropped,
            len(problems),
        )

    return validated


class RetryChain:
    """At most one background chain that re-runs ``attempt`` with a doubling delay until it returns False (#22435).

    ``attempt()`` returns True while work still waits. An attempt that raises is logged and retried at the next,
    longer delay: ``fire_and_forget`` only logs a failure, so an unguarded chain would end and strand the work.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._task: asyncio.Task | None = None

    def pending(self) -> bool:
        """Whether a chain is live on the running loop; a task left by a closed loop is finished, not pending."""
        task = self._task
        return task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop()

    def start(self, attempt: Callable[[], Awaitable[bool]], first_delay: float, max_delay: float) -> None:
        """Start the chain unless one is pending."""
        if not self.pending():
            self._task = fire_and_forget(self._run(attempt, first_delay, max_delay), name=self._name)

    async def _run(self, attempt: Callable[[], Awaitable[bool]], delay: float, max_delay: float) -> None:
        while True:
            await asyncio.sleep(delay)
            try:
                if not await attempt():
                    return
            except Exception:  # not BaseException: a cancel still ends the chain
                logger.warning("%s: attempt failed, retrying", self._name, exc_info=True)
            delay = min(delay * 2, max_delay)
