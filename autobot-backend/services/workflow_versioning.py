# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Workflow Version History and Rollback (#2145)

Provides Redis-backed version history for workflow definitions.  Each saved
version is a full snapshot of the workflow data at a point in time.  Versions
are auto-incremented per workflow and stored in two Redis structures:

  workflow:versions:{workflow_id}:list   — sorted set; member = version number
                                           (as string), score = version number
  workflow:versions:{workflow_id}:{ver}  — JSON string; full version record

Usage:
    from services.workflow_versioning import WorkflowVersionStore

    store = WorkflowVersionStore()

    # Snapshot the current state before a change
    version = await store.save_version("wf-abc123", data, notes="before refactor")

    # List all saved versions (newest first)
    summaries = await store.list_versions("wf-abc123")

    # Retrieve a specific snapshot
    wv = await store.get_version("wf-abc123", version=2)

    # Restore a snapshot (returns the stored data dict)
    restored = await store.restore_version("wf-abc123", version=1)

    # Compare two snapshots
    diff = await store.diff_versions("wf-abc123", v1=1, v2=2)

    # Delete a version
    deleted = await store.delete_version("wf-abc123", version=1)
"""

import asyncio
import dataclasses
import functools
import json
from dataclasses import asdict, dataclass
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.time_utils import utc_timestamp as _utc_now

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Redis key helpers
# ---------------------------------------------------------------------------

_KEY_PREFIX = "workflow:versions"


class VersionStoreUnavailable(Exception):
    """The version history could not be reached (routes answer 503, never an empty or missing result)."""


def _list_key(workflow_id: str) -> str:
    """Sorted-set key that tracks all version numbers for *workflow_id*."""
    return f"{_KEY_PREFIX}:{workflow_id}:list"


def _floor_key(workflow_id: str) -> str:
    """High-water mark: the highest version number ever issued; numbers at or below it are never issued again."""
    return f"{_KEY_PREFIX}:{workflow_id}:floor"


#: Reserves the next version number atomically (#23222): max(top of the list, high-water mark) + 1, stored as the
#: new mark. KEYS[1] is the version list (a ZSET), KEYS[2] the high-water mark (a counter only ever raised).
_RESERVE_VERSION_LUA = """
local top = redis.call('ZREVRANGE', KEYS[1], 0, 0)
local highest = tonumber(redis.call('GET', KEYS[2]) or '0')
if top[1] and tonumber(top[1]) > highest then highest = tonumber(top[1]) end
redis.call('SET', KEYS[2], highest + 1)
return highest + 1
"""


def _version_key(workflow_id: str, version: int) -> str:
    """JSON-string key for the full record of a specific version."""
    return f"{_KEY_PREFIX}:{workflow_id}:{version}"


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class WorkflowVersion:
    """Immutable snapshot of a workflow at a given version (#2145)."""

    workflow_id: str
    version: int
    data: Dict[str, Any]
    created_at: str  # ISO-8601 UTC timestamp
    notes: str = ""
    pending: bool = False  # written but not yet applied (a restore in flight): never listed, read or diffed

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable representation; ``pending`` is stored only while it is true."""
        raw = asdict(self)
        if not self.pending:
            del raw["pending"]
        return raw

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "WorkflowVersion":
        """Reconstruct from a stored record dict."""
        return cls(
            workflow_id=raw["workflow_id"],
            version=int(raw["version"]),
            data=raw.get("data", {}),
            created_at=raw["created_at"],
            notes=raw.get("notes", ""),
            pending=bool(raw.get("pending", False)),
        )


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class WorkflowVersionStore:
    """
    Redis-backed workflow version store (#2145).

    All operations are async and use the 'workflows' Redis database for
    consistency with the rest of the workflow services.  Every public method
    returns a safe value (None / False / []) when Redis is unavailable.
    """

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def save_version(
        self,
        workflow_id: str,
        data: Dict[str, Any],
        notes: str = "",
        *,
        pending: bool = False,
    ) -> int | None:
        """
        Persist *data* as the next version of *workflow_id* (#2145).

        The version number is auto-incremented: if the workflow already has
        versions [1, 2, 3] the new version will be 4.  Version numbering
        starts at 1.

        Args:
            workflow_id: Workflow being snapshotted.
            data: Full workflow data dict to store.
            notes: Optional human-readable annotation for this version.
            pending: Store the row hidden from list/get/diff until ``publish_version`` (a restore not yet applied).

        Returns:
            The new version number on success, None when Redis is unavailable.
        """
        redis = await get_async_redis_client(database="workflows")
        if redis is None:
            logger.error("save_version: Redis unavailable for workflow %s", workflow_id)
            return None

        version = await self._next_version(redis, workflow_id)
        record = WorkflowVersion(
            workflow_id=workflow_id, version=version, data=data, created_at=_utc_now(), notes=notes, pending=pending
        )
        await self._write_record(redis, record)
        logger.info("Saved version %d for workflow %s (notes=%r)", version, workflow_id, notes)
        return version

    async def publish_version(self, workflow_id: str, version: int) -> None:
        """Make a pending row visible; raises ``VersionStoreUnavailable`` when it cannot be published.

        A pending row that is never published (the restore failed and its cleanup delete failed too) stays
        hidden from list/get/diff and only leaves a gap in the version numbering.
        """
        redis = await get_async_redis_client(database="workflows")
        raw = await redis.get(_version_key(workflow_id, version)) if redis is not None else None
        if raw is None:
            raise VersionStoreUnavailable("version history is unavailable")
        record = json.loads(raw)
        record.pop("pending", None)
        await redis.set(_version_key(workflow_id, version), json.dumps(record, ensure_ascii=False))

    async def delete_version(self, workflow_id: str, version: int) -> bool:
        """
        Remove version *version* from *workflow_id*'s history (#2145).

        Args:
            workflow_id: Target workflow.
            version: Version number to remove.

        Returns:
            True when the version existed and was removed; False otherwise.
        """
        redis = await get_async_redis_client(database="workflows")
        if redis is None:
            logger.error("delete_version: Redis unavailable for workflow %s", workflow_id)
            return False

        # Every issued number is already under the high-water mark (_next_version), so deleting never frees one.
        deleted = await redis.delete(_version_key(workflow_id, version))
        await redis.zrem(_list_key(workflow_id), str(version))

        if deleted:
            logger.info("Deleted version %d for workflow %s", version, workflow_id)
        else:
            logger.warning(
                "delete_version: version %d not found for workflow %s",
                version,
                workflow_id,
            )

        return bool(deleted)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def list_versions(self, workflow_id: str, *, strict: bool = False) -> List[Dict[str, Any]]:
        """
        Return version summaries for *workflow_id*, newest first (#2145).

        Each summary contains: workflow_id, version, created_at, notes.
        The full data payload is omitted to keep responses lightweight.

        Args:
            workflow_id: Target workflow.
            strict: Raise ``VersionStoreUnavailable`` instead of returning ``[]`` when Redis is down,
                so a route can tell an outage from a workflow with no versions (#20711).

        Returns:
            List of summary dicts sorted by version descending.  Empty list
            when no versions exist (or Redis is unavailable and ``strict`` is false).
        """
        redis = await get_async_redis_client(database="workflows")
        if redis is None:
            logger.error("list_versions: Redis unavailable for workflow %s", workflow_id)
            if strict:
                raise VersionStoreUnavailable("version history is unavailable")
            return []

        # zrevrange returns members ordered by score descending (newest version first)
        version_strs = await redis.zrevrange(_list_key(workflow_id), 0, -1)
        if not version_strs:
            return []

        summaries: List[Dict[str, Any]] = []
        for v_str in version_strs:
            raw = await redis.get(_version_key(workflow_id, int(v_str)))
            if raw is None:
                # Sorted-set entry exists but the record was deleted; skip gracefully.
                logger.warning(
                    "list_versions: record missing for workflow %s version %s",
                    workflow_id,
                    v_str,
                )
                continue
            record = json.loads(raw)
            if record.get("pending"):
                continue  # a restore that is not applied yet
            summaries.append(_summary(record))

        return summaries

    async def get_version(self, workflow_id: str, version: int, *, strict: bool = False) -> WorkflowVersion | None:
        """
        Retrieve the full snapshot for *workflow_id* at *version* (#2145).

        Args:
            workflow_id: Target workflow.
            version: Specific version number to retrieve.
            strict: Raise ``VersionStoreUnavailable`` when Redis is down instead of returning None.

        Returns:
            WorkflowVersion dataclass, or None when not found.
        """
        redis = await get_async_redis_client(database="workflows")
        if redis is None:
            logger.error("get_version: Redis unavailable for workflow %s", workflow_id)
            if strict:
                raise VersionStoreUnavailable("version history is unavailable")
            return None

        raw = await redis.get(_version_key(workflow_id, version))
        if raw is None:
            logger.warning(
                "get_version: version %d not found for workflow %s",
                version,
                workflow_id,
            )
            return None

        record = WorkflowVersion.from_dict(json.loads(raw))
        return None if record.pending else record

    async def restore_version(self, workflow_id: str, version: int) -> Dict[str, Any] | None:
        """
        Return the data dict stored in *version* of *workflow_id* (#2145).

        The caller is responsible for applying the returned data to the live
        workflow.  This method only retrieves the snapshot; it does not modify
        any live workflow state.

        Args:
            workflow_id: Target workflow.
            version: Version number to restore from.

        Returns:
            The workflow data dict stored in that version, or None when the
            version does not exist.
        """
        wv = await self.get_version(workflow_id, version)
        if wv is None:
            return None

        logger.info("Restoring workflow %s to version %d", workflow_id, version)
        return wv.data

    async def diff_versions(
        self,
        workflow_id: str,
        v1: int,
        v2: int,
        *,
        strict: bool = False,
    ) -> Dict[str, Any] | None:
        """
        Compare two versions of *workflow_id* and return a diff (#2145).

        Only top-level keys of the ``steps`` list are compared.  Steps are
        matched by their ``step_id`` field; steps present in one version but
        not the other are reported as added/removed.  Steps present in both
        are compared field-by-field and reported as modified when they differ.

        Args:
            workflow_id: Target workflow.
            v1: First (older) version number.
            v2: Second (newer) version number.
            strict: Raise ``VersionStoreUnavailable`` when Redis is down instead of returning None.

        Returns:
            Dict with keys ``added``, ``removed``, ``modified`` (steps) and
            ``changed_fields`` (every other top-level field, {key: {from, to}})
            when both versions exist; None when either version is missing.
        """
        wv1 = await self.get_version(workflow_id, v1, strict=strict)
        wv2 = await self.get_version(workflow_id, v2, strict=strict)

        if wv1 is None or wv2 is None:
            missing = v1 if wv1 is None else v2
            logger.warning(
                "diff_versions: version %d not found for workflow %s",
                missing,
                workflow_id,
            )
            return None

        diff = _diff_step_lists(wv1.data.get("steps", []), wv2.data.get("steps", []))
        diff["changed_fields"] = _changed_fields(_without_steps(wv1.data), _without_steps(wv2.data))
        return diff

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _next_version(redis: Any, workflow_id: str) -> int:
        """Reserve one above the highest version that exists or was ever issued, starting at 1 (#2145, #20711, #23222).

        One Lua script reads the list's top and the high-water mark and stores the new number as the mark, so two
        workers can never be issued the same number, and a deleted number is never issued again.
        """
        return int(await redis.eval(_RESERVE_VERSION_LUA, 2, _list_key(workflow_id), _floor_key(workflow_id)))

    @staticmethod
    async def _write_record(redis: Any, record: WorkflowVersion) -> None:
        """Write the record, then list it; a failure between the two leaves neither behind."""
        key = _version_key(record.workflow_id, record.version)
        try:
            await redis.set(key, json.dumps(record.to_dict(), ensure_ascii=False))
            await redis.zadd(_list_key(record.workflow_id), {str(record.version): float(record.version)})
        except BaseException:  # the list may or may not have applied it (e.g. a timeout): undo both
            await asyncio.shield(WorkflowVersionStore._drop_orphan(redis, record))
            raise

    @staticmethod
    async def _drop_orphan(redis: Any, record: WorkflowVersion) -> None:
        try:
            await redis.delete(_version_key(record.workflow_id, record.version))
            await redis.zrem(_list_key(record.workflow_id), str(record.version))
        except Exception:
            logger.error("save_version: could not drop the unlisted record %s", record.version, exc_info=True)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _summary(record: Dict[str, Any]) -> Dict[str, Any]:
    """Strip the data payload from a stored record, returning only metadata (#2145)."""
    return {
        "workflow_id": record.get("workflow_id", ""),
        "version": record.get("version"),
        "created_at": record.get("created_at", ""),
        "notes": record.get("notes", ""),
    }


def _diff_step_lists(
    steps_v1: List[Dict[str, Any]],
    steps_v2: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Compute added/removed/modified steps between two step lists (#2145).

    Steps are identified by their ``step_id`` field.  A step with the same
    step_id but any changed field is considered modified; the diff entry
    contains only the keys that differ.

    Args:
        steps_v1: Steps from the older version.
        steps_v2: Steps from the newer version.

    Returns:
        Dict with keys:
            added    — list of step dicts present in v2 but not v1
            removed  — list of step dicts present in v1 but not v2
            modified — list of dicts {step_id, changed_fields: {key: {from, to}}}
    """
    index_v1 = {s.get("step_id"): s for s in steps_v1 if s.get("step_id")}
    index_v2 = {s.get("step_id"): s for s in steps_v2 if s.get("step_id")}

    ids_v1 = set(index_v1)
    ids_v2 = set(index_v2)

    added = [index_v2[sid] for sid in sorted(ids_v2 - ids_v1)]
    removed = [index_v1[sid] for sid in sorted(ids_v1 - ids_v2)]

    modified: List[Dict[str, Any]] = []
    for sid in sorted(ids_v1 & ids_v2):
        changed = _changed_fields(_without_step_progress(index_v1[sid]), _without_step_progress(index_v2[sid]))
        if changed:
            modified.append({"step_id": sid, "changed_fields": changed})

    return {"added": added, "removed": removed, "modified": modified}


# Run progress that snapshots written at creation before #20711 carried (the ``to_status_dict`` shape).
# They are not part of the definition a restore applies, so a diff must not report them as changes.
_RUN_PROGRESS_FIELDS = frozenset(
    {
        "workflow_id",
        "session_id",
        "current_step",
        "total_steps",
        "is_paused",
        "is_cancelled",
        "phase",
        "active_service",
        "created_at",
        "started_at",
        "completed_at",
        "user_interventions",
        "trigger_payload",
        "status",
    }
)


_STEP_PROGRESS_FIELDS = frozenset({"status", "started_at", "completed_at", "risk_tier"})


# Definition fields a pre-#20711 creation snapshot (``to_status_dict``) never stored. A restore applies
# the model defaults for them, so an absent value compares as that default, not as an edit.
_LEGACY_ABSENT_STEP_FIELDS = ("estimated_duration", "step_type", "step_config")


@functools.lru_cache(maxsize=1)
def _legacy_step_defaults() -> Dict[str, Any]:
    """The ``WorkflowStep`` defaults for the fields old snapshots lack (one source: the model)."""
    from services.workflow_automation.models import WorkflowStep  # here: avoids a package import cycle

    found = {f.name: f.default for f in dataclasses.fields(WorkflowStep)}
    return {name: found[name] for name in _LEGACY_ABSENT_STEP_FIELDS}


def _without_step_progress(step: Dict[str, Any]) -> Dict[str, Any]:
    """A step snapshot minus run progress, with legacy-absent definition fields defaulted (#20711)."""
    kept = {k: v for k, v in step.items() if k not in _STEP_PROGRESS_FIELDS}
    return {**_legacy_step_defaults(), **kept}


def _without_steps(data: Dict[str, Any]) -> Dict[str, Any]:
    """The definition fields of a version payload other than its step list (#20711)."""
    return {k: v for k, v in data.items() if k != "steps" and k not in _RUN_PROGRESS_FIELDS}


def _changed_fields(
    step_v1: Dict[str, Any],
    step_v2: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """
    Return fields that differ between two step dicts (#2145).

    Result maps field name → {from: old_value, to: new_value}.
    """
    all_keys = set(step_v1) | set(step_v2)
    return {k: {"from": step_v1.get(k), "to": step_v2.get(k)} for k in all_keys if step_v1.get(k) != step_v2.get(k)}
