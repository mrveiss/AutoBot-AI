# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The operator's durable decision to let a plugin run in this process (#17421).

``plugin_enable_state`` is the system of record. Startup imports only the plugins it lists as
enabled (``plugin_enable_gate.DatabaseEnableGate``); the load route refuses the rest; enable and
disable are admin routes that write a durable audit entry first.

Two reserved rows are not plugins: ``__baseline__`` (the one-time grandfathering ran) and
``__last_start__`` (its ``updated_at`` is when a backend last finished admitting plugins).
"""

import asyncio
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import partial
from typing import Any, Awaitable, Callable, List, Mapping, Tuple

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_sdk import PluginLoader, PluginRegistry
from autobot_shared.plugin_sdk.base import BasePlugin, PluginStatus
from autobot_shared.plugin_sdk.capabilities import set_grant_source
from autobot_shared.plugin_sdk.hooks import set_activity_refresher
from autobot_shared.plugin_sdk.lifecycle import enable_attributed
from autobot_shared.plugin_sdk.package_order import (
    follow_order,
    parent_active,
    switch_off,
    switch_off_orphans,
    switching_off,
)
from autobot_shared.principal import resolve_audit_actor_id
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.store_authority import system_of_record
from plugin_approvals import approved_capabilities
from plugin_content_checksum import checksum_async
from plugin_refusals import (
    PluginDiscoverResponse,
    discovery_listing,
    enable_claim_fault,
    raise_missing,
    refuse_enable,
    refuse_load,
)
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from user_management.database import get_async_session_factory
from user_management.models.plugin_enable_state import PluginEnableState

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("plugin_enable_state")

#: Longest one read of the table may take on the dispatch path (#21944); a slower read counts as unreadable. It
#: also bounds discovery's reads and the disable that unloading a package with routes records (#18015).
PLUGIN_ENABLE_READ_TIMEOUT_S = env_float_clamped("AUTOBOT_PLUGIN_ENABLE_READ_TIMEOUT_S", 2.0, min_v=0.1, max_v=60.0)
#: How long dispatch trusts its read of the table (#21944). Every worker converges on an admin's decision within
#: this many seconds; the table stays the single source of truth, so there is no cross-worker channel.
PLUGIN_ENABLE_CACHE_TTL_S = env_float_clamped("AUTOBOT_PLUGIN_ENABLE_CACHE_TTL_S", 5.0, min_v=0.0, max_v=300.0)

#: Row recording that the one-time grandfathering ran. Not a plugin name, so never enabled or listed.
BASELINE_ROW = "__baseline__"
#: Row whose ``updated_at`` is the previous backend start; the reference the grandfather scope compares to.
LAST_START_ROW = "__last_start__"
RESERVED_ROWS = frozenset({BASELINE_ROW, LAST_START_ROW})
SOURCE_GRANDFATHERED = "grandfathered"
SOURCE_ADMIN = "admin"
SOURCE_BUNDLED = "bundled"
SOURCE_SYSTEM = "system"
SYSTEM_ACTOR = "system"

Row = tuple[str, bool, str, str]

#: One lock per plugin name (names are validated against discovery first, so the map stays bounded).
_decision_locks: dict[str, asyncio.Lock] = {}
_claims_lock = asyncio.Lock()  # held over an enable's claim check and its write

#: Plugins an admin disabled while this process was running. Startup admission reads the table, then imports
#: later; a disable committed in between is recorded here (synchronously, after the write) so the import is refused.
_disabled_here: set[str] = set()

#: Bumped by every write through any store in this process, so a read cached before a local decision is never applied.
_write_generation = 0
_UNCHANGED: Any = object()
#: Columns a conflicting upsert overwrites; the key and ``plugin_name`` stay.
_CONFLICT_COLUMNS = frozenset({"enabled", "source", "decided_by", "updated_at", "content_sha256"})


def clear_disabled_in_this_process() -> None:
    """Forget the in-process disables: a new admission reads the table, which already holds them."""
    _disabled_here.clear()


def disabled_in_this_process(plugin_name: str) -> bool:
    """True when an admin disabled *plugin_name* since this process started (and has not re-enabled it)."""
    return plugin_name in _disabled_here


def _note_write() -> None:
    """A decision was written here: drop every cached read, which may predate it."""
    global _write_generation
    _write_generation += 1


_refresher_installed: list["PluginEnableStore"] = []


def install_activity_refresher(store: "PluginEnableStore") -> None:
    """Make *store* the table dispatch reads, once per process (called at startup); a later call changes nothing."""
    if not _refresher_installed:
        _refresher_installed.append(store)
        set_activity_refresher(lambda: sync_plugin_status(store))
        set_grant_source(_read_approval)  # #17459: approvals outlive a restart and reach every worker


async def _read_approval(plugin_name: str, declared: List[str]) -> List[str]:
    """:func:`approved_capabilities`, given no longer than one read of the enable table; a timeout adds nothing."""
    return await asyncio.wait_for(approved_capabilities(plugin_name, declared), PLUGIN_ENABLE_READ_TIMEOUT_S)


def reset_activity_refresher() -> None:
    """Forget the installed store and the SDK's refresher (tests)."""
    _refresher_installed.clear()
    set_activity_refresher(None)
    set_grant_source(None)


async def sync_plugin_status(store: "PluginEnableStore", plugins: Mapping[str, BasePlugin] | None = None) -> None:
    """Make every loaded plugin's status follow the recorded decision, as of at most the TTL ago (#21944).

    Only a plugin with a row is touched; a disabled one is switched off, and an enabled one that an admin disabled
    earlier is switched back on unless this process disabled it since. A table that cannot be read changes nothing.

    Parents are followed before their children, and a child whose parent is not running and enabled is off
    whatever its own row says (#23843). That needs no read, and no row is rewritten for it.
    """
    loaded = PluginRegistry().get_all_plugins() if plugins is None else plugins
    if not loaded:
        return
    generation, decisions = await store.cached_decisions()
    everyone = {**PluginRegistry().get_all_plugins(), **loaded}
    # Disables first (the sort is stable), so a package that takes over another's claim never runs beside it.
    for name in sorted(follow_order(loaded), key=lambda n: (decisions or {}).get(n, True)):
        plugin = loaded[name]
        lock = _decision_locks.setdefault(name, asyncio.Lock())
        if decisions is None or name not in decisions or lock.locked():  # locked: a local decision is mid-flight
            continue
        async with lock:
            if generation == _write_generation:  # a local decision since the read means the read is stale
                try:
                    await _follow_decision(name, plugin, decisions[name], everyone)
                except Exception:  # noqa: BLE001 -- one plugin must not stop the others from following
                    logger.error("Plugin %s could not follow its recorded decision", name, exc_info=True)
    await switch_off_orphans(everyone)


async def _follow_decision(name: str, plugin: BasePlugin, enabled: bool, plugins: Mapping[str, BasePlugin]) -> None:
    if not enabled and plugin.status == PluginStatus.ENABLED:
        logger.info("Plugin %s disabled by another worker; switching it off here", name)
        await switch_off(plugin)
    elif enabled and plugin.status == PluginStatus.DISABLED and not disabled_in_this_process(name):
        if parent_active(plugin.manifest, plugins):
            logger.info("Plugin %s is enabled and may run; switching it on here", name)
            await _enable_under_parent(plugin, plugins)


async def _enable_under_parent(plugin: BasePlugin, plugins: Mapping[str, BasePlugin]) -> None:
    """Enable *plugin*, then look again: its parent may have been switched off while it was enabling (#23843).

    A plugin whose ``disable()`` is still running is left for the next dispatch.
    """
    if switching_off(plugin.manifest.name):
        return
    await enable_attributed(plugin)
    if not parent_active(plugin.manifest, plugins):
        await switch_off(plugin)


def _upsert(session: Any, name: str, enabled: bool, source: str, actor: str, checksum: Any = _UNCHANGED) -> Any:
    """Insert-or-update one row; ``updated_at`` is set explicitly because a conflict update skips ``onupdate``.

    *checksum* (#21926) is written only when given: a plain disable or system write leaves the recorded one alone.
    """
    dialect = session.get_bind().dialect.name
    insert = sqlite_insert if dialect == "sqlite" else postgresql_insert
    values = {
        "plugin_name": name,
        "enabled": enabled,
        "source": source,
        "decided_by": actor,
        "updated_at": datetime.now(timezone.utc),
    }
    if checksum is not _UNCHANGED:
        values["content_sha256"] = checksum
    stmt = insert(PluginEnableState).values(**values)
    changed = {k: stmt.excluded[k] for k in values if k in _CONFLICT_COLUMNS}
    return stmt.on_conflict_do_update(index_elements=["plugin_name"], set_=changed)


class PluginEnableStore:
    """Reads and writes ``plugin_enable_state``; *session_factory* is injectable for tests."""

    def __init__(self, session_factory: Callable[[], Any] | None = None) -> None:
        self._session_factory = session_factory
        self._cached: tuple[float, int, dict[str, bool] | None] | None = None
        self._read_lock = asyncio.Lock()  # single flight: one read of the table refills the cache for all callers

    def _session(self) -> Any:
        return (self._session_factory or get_async_session_factory())()

    async def enabled_names(self) -> set[str]:
        async with self._session() as session:
            rows = await session.execute(
                select(PluginEnableState.plugin_name).where(
                    PluginEnableState.enabled.is_(True), PluginEnableState.plugin_name.not_in(RESERVED_ROWS)
                )
            )
            return set(rows.scalars())

    async def decisions(self) -> dict[str, bool]:
        """Every plugin's recorded decision (reserved rows excluded), read fresh."""
        async with self._session() as session:
            rows = await session.execute(
                select(PluginEnableState.plugin_name, PluginEnableState.enabled).where(
                    PluginEnableState.plugin_name.not_in(RESERVED_ROWS)
                )
            )
            return {name: bool(enabled) for name, enabled in rows}

    def _fresh(self) -> tuple[int, dict[str, bool] | None] | None:
        cached = self._cached
        if cached and cached[1] == _write_generation and time.monotonic() - cached[0] < PLUGIN_ENABLE_CACHE_TTL_S:
            return cached[1], cached[2]
        return None

    async def cached_decisions(self) -> tuple[int, dict[str, bool] | None]:
        """``(write generation, decisions)`` from a read at most ``PLUGIN_ENABLE_CACHE_TTL_S`` old (#21944).

        Dispatch reads the table through this, so a decision made on any worker reaches every worker within the
        TTL. Concurrent callers share one read (single flight). A read that fails or exceeds
        ``PLUGIN_ENABLE_READ_TIMEOUT_S`` is remembered for the same TTL and yields ``None``: statuses stay as they
        are, so an unreadable or slow table delays a remote disable by up to the TTL per retry (fail static).
        """
        if (hit := self._fresh()) is not None:
            return hit
        async with self._read_lock:
            if (hit := self._fresh()) is not None:
                return hit
            started, generation = time.monotonic(), _write_generation
            try:
                fresh: dict[str, bool] | None = await asyncio.wait_for(self.decisions(), PLUGIN_ENABLE_READ_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 -- includes the timeout; keep dispatching on current statuses
                logger.warning("Plugin enable state unreadable, keeping current plugin statuses: %r", exc)
                fresh = None
            self._cached = (started, generation, fresh)
            return generation, fresh

    async def content_sha256(self, plugin_name: str) -> str | None:
        """The checksum recorded when an admin enabled *plugin_name* (#21926), or None when none was recorded."""
        async with self._session() as session:
            row = await session.get(PluginEnableState, plugin_name)
            return row.content_sha256 if row is not None else None

    async def is_enabled(self, plugin_name: str) -> bool:
        return plugin_name in await self.enabled_names()

    async def has_baseline(self) -> bool:
        async with self._session() as session:
            return await session.get(PluginEnableState, BASELINE_ROW) is not None

    async def last_start(self) -> datetime | None:
        """When a backend last finished admitting plugins, or None when none ever recorded it."""
        async with self._session() as session:
            row = await session.get(PluginEnableState, LAST_START_ROW)
        if row is None:
            return None
        return row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=timezone.utc)

    async def touch_start(self) -> None:
        """Record now as this backend's start (an explicit ``updated_at``, so an unchanged row still moves)."""
        await self.put([(LAST_START_ROW, False, SOURCE_SYSTEM, SYSTEM_ACTOR)])

    async def put(self, rows: List[Row], content_sha256: Mapping[str, str | None] | None = None) -> None:
        """Upsert ``(plugin_name, enabled, source, decided_by)`` rows in one transaction.

        A native upsert, so two writers of the same new row both succeed (last write wins) instead of the
        second raising ``IntegrityError`` as a read-then-insert ``merge`` would. A name in *content_sha256* has
        that checksum recorded with its row (None clears it); other rows keep theirs (#21926).
        """
        sums = content_sha256 or {}
        async with self._session() as session:
            for name, enabled, source, actor in rows:
                await session.execute(_upsert(session, name, enabled, source, actor, sums.get(name, _UNCHANGED)))
            await session.commit()
        _note_write()

    async def known_names(self) -> set[str]:
        """Every plugin with a row, enabled or not (an admin's disable is a row)."""
        async with self._session() as session:
            rows = await session.execute(
                select(PluginEnableState.plugin_name).where(PluginEnableState.plugin_name.not_in(RESERVED_ROWS))
            )
            return set(rows.scalars())

    async def write_baseline(self, rows: List[Row], before_commit: Callable[[], Awaitable[None]]) -> bool:
        """Claim the baseline and write *rows* once; see :meth:`insert_once`."""
        baseline = (BASELINE_ROW, False, SOURCE_GRANDFATHERED, SYSTEM_ACTOR)
        return await self.insert_once([baseline] + rows, before_commit)

    async def insert_once(self, rows: List[Row], before_commit: Callable[[], Awaitable[None]]) -> bool:
        """Insert *rows*, run *before_commit* (the audit), then commit, all in one transaction.

        A concurrent boot inserting the same primary key blocks until the winner commits, then fails with
        ``IntegrityError`` and gets False: the audit runs and the rows are written exactly once. A failing
        *before_commit* rolls everything back. Existing rows are never overwritten.
        """
        async with self._session() as session:
            for name, enabled, source, actor in rows:
                session.add(PluginEnableState(plugin_name=name, enabled=enabled, source=source, decided_by=actor))
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
                return False
            await before_commit()
            await session.commit()
        _note_write()
        return True


async def audit_decision(action: AuditAction, plugin_name: str, actor: str, **details: Any) -> None:
    """Write the durable audit entry; the decision is not made without one."""
    written = await audit_log(
        action,
        durable=True,
        user_id=actor,
        resource=f"plugin:{plugin_name}",
        details={"plugin": plugin_name, **details},
    )
    if not written:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "audit trail unavailable; plugin state not changed")


async def require_enabled(
    plugin_name: str, store: PluginEnableStore | None = None, loader: PluginLoader | None = None
) -> None:
    """403 unless an admin has enabled *plugin_name*; guards the load route.

    With *loader*, also 409 with the reason when the package is refused or what it requires is not running (#23843).
    """
    store = store or PluginEnableStore()
    if not await store.is_enabled(plugin_name):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"Plugin {plugin_name} is not enabled; an admin must enable it first"
        )
    if loader is not None:
        await refuse_load(loader, plugin_name, store)


async def with_enabled(listing: PluginDiscoverResponse, store: PluginEnableStore) -> PluginDiscoverResponse:
    """Add ``enabled`` to each discovered manifest: the recorded decision, None while the table cannot be read.

    For display. The load route asks :func:`require_enabled`, which never takes unknown for yes.
    """
    try:
        enabled = await asyncio.wait_for(store.enabled_names(), PLUGIN_ENABLE_READ_TIMEOUT_S)
    except Exception as error:  # noqa: BLE001 -- discovery still answers
        logger.warning("Plugin enable state unreadable, discovery reports it as unknown: %s", describe_failure(error))
        enabled = None
    for entry in listing.discovered:
        entry["enabled"] = None if enabled is None else entry["name"] in enabled
    return listing


class _BoundedNames:
    """The store's ``enabled_names`` for the discovery listing: a slow read counts as unreadable."""

    def __init__(self, store: PluginEnableStore) -> None:
        self._store = store

    async def enabled_names(self) -> set[str]:
        return await asyncio.wait_for(self._store.enabled_names(), PLUGIN_ENABLE_READ_TIMEOUT_S)


async def discovery_with_state(loader: PluginLoader, store: PluginEnableStore | None = None) -> PluginDiscoverResponse:
    """What ``GET /plugins/discover`` answers: :func:`discovery_listing` with each package's ``enabled``."""
    store = store or PluginEnableStore()
    return await with_enabled(await discovery_listing(loader, _BoundedNames(store)), store)


async def decide_plugin_enabled(
    plugin_name: str,
    enabled: bool,
    user: dict,
    loader: PluginLoader,
    store: PluginEnableStore | None = None,
) -> Tuple[bool, bool]:
    """Audit, persist and apply an admin's enable or disable of *plugin_name* (#17421).

    Returns ``(loaded in this process, its own disable step did not fail)``. The status flip applies here at once;
    the decision is durable and every other worker follows it within ``PLUGIN_ENABLE_CACHE_TTL_S`` (#21944).
    An enable also records the checksum of the plugin's files (#21926).
    """
    plugin = PluginRegistry().get_plugin(plugin_name)
    known = plugin is not None or any(m.name == plugin_name for m in loader.discover_plugins())
    if plugin_name in RESERVED_ROWS or not known:
        raise_missing(loader, plugin_name, refuse=enabled and plugin_name not in RESERVED_ROWS)
    checksum = await _enable_checksum(loader, plugin_name) if enabled else _UNCHANGED
    async with _claims_lock if enabled else nullcontext():  # no two enables pass the claim check at once
        recheck = None
        if enabled:  # #23843: a refused package is not enabled. A disable always is made.
            state = store or PluginEnableStore()
            manifests = await refuse_enable(loader, plugin_name, state)
            recheck = partial(enable_claim_fault, manifests, plugin_name, state, loader.refused)
        async with _decision_locks.setdefault(plugin_name, asyncio.Lock()):
            # One unit: persist and apply together, so two decisions for one plugin cannot interleave and leave this
            # worker's status opposite to the durable record. Re-read the instance: an unload may have run meanwhile.
            plugin = PluginRegistry().get_plugin(plugin_name)
            clean = await _persist_and_apply(plugin_name, enabled, user, plugin, store, checksum, recheck)
    await _follow_family(plugin_name, store or PluginEnableStore())  # outside the lock: it takes the children's
    return plugin is not None, clean


async def _follow_family(plugin_name: str, store: PluginEnableStore) -> None:
    """Switch the loaded children of *plugin_name* with it, at once in this process (#23843).

    The decision is already recorded, so a child that fails to follow is logged and never fails the request.
    """
    loaded = PluginRegistry().get_all_plugins()
    if not any(plugin.manifest.extends == plugin_name for plugin in loaded.values()):
        return
    try:
        await sync_plugin_status(store, loaded)
    except Exception:  # noqa: BLE001 -- the next dispatch follows again
        logger.error("Plugin %s: its children could not follow the decision", plugin_name, exc_info=True)
        await switch_off_orphans(loaded)


async def _enable_checksum(loader: PluginLoader, plugin_name: str) -> str | None:
    """Checksum of the plugin's files for the enable record; None (unrecorded) when its directory is unknown."""
    plugin_dir = loader._manifest_dirs.get(plugin_name)
    if plugin_dir is None:
        logger.warning("Plugin %s: directory unknown at enable, no content checksum recorded", plugin_name)
        return None
    return await checksum_async(plugin_dir)


async def _persist_and_apply(
    plugin_name: str,
    enabled: bool,
    user: dict,
    plugin: Any,
    store: PluginEnableStore | None,
    checksum: Any,
    recheck: Callable[[], Awaitable[HTTPException | None]] | None = None,
) -> bool:
    """Audit, write the decision, then flip the loaded plugin's status; the caller holds the plugin's lock.

    False when a disable was asked and the plugin's own ``disable()`` raised. *recheck* runs after the write: the
    claim lock is one process's, so another worker may have written a rival's enable meanwhile (#23843).
    """
    actor = resolve_audit_actor_id(user) or "unknown"
    action = AuditAction.PLUGIN_ENABLE if enabled else AuditAction.PLUGIN_DISABLE
    await audit_decision(action, plugin_name, actor, loaded=plugin is not None)
    sums = {} if checksum is _UNCHANGED else {plugin_name: checksum}
    await (store or PluginEnableStore()).put([(plugin_name, enabled, SOURCE_ADMIN, actor)], sums)
    if recheck is not None and (fault := await recheck()) is not None:
        await _take_back(plugin_name, actor, plugin, store or PluginEnableStore())
        raise fault
    (_disabled_here.discard if enabled else _disabled_here.add)(plugin_name)
    if plugin is not None and not enabled:
        return await switch_off(plugin)  # one that raises still leaves it off, and its children still follow
    if plugin is not None and parent_active(plugin.manifest, PluginRegistry().get_all_plugins()):
        await _enable_under_parent(plugin, PluginRegistry().get_all_plugins())
    return True


async def _take_back(plugin_name: str, actor: str, plugin: Any, store: PluginEnableStore) -> None:
    """Undo an enable just written whose claim did not hold.

    Written before it is audited, unlike a decision: off is the safe side, and an audit that fails must not leave
    two claimants enabled.
    """
    await store.put([(plugin_name, False, SOURCE_ADMIN, actor)])
    _disabled_here.add(plugin_name)
    if plugin is not None:
        await switch_off(plugin)
    await audit_decision(AuditAction.PLUGIN_DISABLE, plugin_name, actor, taken_back="shared claim")


def plugin_decision_message(plugin_name: str, enabled: bool, loaded: bool, clean: bool = True) -> str:
    """What an admin is told: the decision is durable and every worker follows it within the TTL (#21944)."""
    verb = "enabled" if enabled else "disabled"
    if enabled and not loaded:
        return f"Plugin {plugin_name} enabled; load it or restart to activate"
    running = PluginRegistry().get_all_plugins()
    if enabled and plugin_name in running and not parent_active(running[plugin_name].manifest, running):
        parent = running[plugin_name].manifest.extends
        return f"Plugin {plugin_name} enabled; it stays off here until its parent '{parent}' is loaded and enabled"
    message = f"Plugin {plugin_name} {verb}; other workers apply it within {PLUGIN_ENABLE_CACHE_TTL_S:g} seconds"
    if clean:
        return message
    return f"{message}; its own shutdown step failed; restart the backend to release what it holds"
