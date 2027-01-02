# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Abstract Connector Base Class

Issue #1254: Defines the interface every source connector must implement.
Concrete connectors subclass AbstractConnector and register via
@ConnectorRegistry.register("<type>").
Issue #8144: Added fetch_with_retry(), should_retry(), backoff_time() for
built-in exponential-backoff retry on transient HTTP errors.
Issue #8145: Added auth_schema() classmethod for typed credential declarations.
Issue #8146: sync() skips already-processed sources on restart (sync_marks.py).
Issue #8152: Added config_version and migrate_config() hook.
"""

import asyncio
import json
import uuid
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, TypeVar

from autobot_shared.datetime_utils import datetime_now
from autobot_shared.logging_manager import get_logger
from autobot_shared.poll_loop_scheduler import honour_pending_cancellation
from autobot_shared.ssot_constants import RetryConfig
from autobot_shared.time_utils import parse_utc_iso
from knowledge.connectors.claim import leave_out_key_material, new_tally, settle_stored_source, writing_for
from knowledge.connectors.job_state import job_key
from knowledge.connectors.listing import noting_listing_gaps
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ConnectorStatus,
    ContentResult,
    SourceInfo,
    SourceLeftOut,
    SyncResult,
)
from knowledge.connectors.sync_lease import ConnectorSyncLeaseLost, raise_if_sync_lease_lost
from knowledge.connectors.sync_marks import SyncMarks, ts_only_noted, was_read

T = TypeVar("T")

# Issue #8144: Default retryable HTTP status codes for fetch_with_retry().
_DEFAULT_RETRYABLE_STATUS: tuple = (429, 500, 502, 503, 504)

_JOB_TTL_S = 86400  # 24 h

CONNECTOR_SOURCE_TYPE = "connector"  # metadata.source_type of every connector-synced fact; retention exempts it


class RetryableError(Exception):
    """Signals a transient failure that fetch_with_retry should retry (Issue #8144)."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


class AbstractConnector(SyncMarks, ABC):
    """Base class for all knowledge source connectors.

    Subclasses must set the class attribute ``connector_type`` and implement
    the four abstract methods.  The default ``sync()`` method orchestrates
    change detection → fetch → ingest and can be overridden when a connector
    needs a custom sync strategy.

    Subclasses SHOULD also declare their setup-complexity ``tier`` (Issue #4421):

    * ``tier = 0`` — Zero-config. Works immediately once the target is
      reachable (local file server, unauthenticated web crawl, local audio).
    * ``tier = 1`` — Needs a free API key or env var (e.g. Notion integration
      token, RSS with key).
    * ``tier = 2`` — Needs credentials, OAuth, a cookie, or a private DB
      connection string (e.g. database, GitHub private repos).

    The tier is surfaced to the UI via ``/knowledge_base/connector_types`` so
    users see a readiness badge before they start filling out the config form.
    """

    connector_type: str = ""
    tier: int = 0
    __plain_config_fields__: frozenset = frozenset()  # credential-looking config names that are plain settings (#22629)
    __legacy_credential_fields__: frozenset = frozenset()  # aliases old records still hold a credential under (#22629)
    config_version: int = 1

    # Issue #12659: API field name holding a file's last-modified timestamp,
    # used by the shared _detect_changes_via_file_listing() helper.
    _modified_time_field: str = "modifiedTime"

    @classmethod
    def migrate_config(cls, stored_version: int, config: dict) -> dict:
        """Migrate config dict from stored_version to current config_version.

        No-op by default — subclasses override and apply sequential migrations.
        Issue #8152.
        """
        return config

    def __init__(self, config: ConnectorConfig) -> None:
        self.config = config
        self.logger = get_logger("%s.%s" % (__name__, self.connector_type or type(self).__name__))

    # ------------------------------------------------------------------
    # Abstract interface — every connector MUST implement these
    # ------------------------------------------------------------------

    @abstractmethod
    async def test_connection(self) -> bool:
        """Verify that the source is reachable and credentials are valid."""

    @abstractmethod
    async def discover_sources(self) -> List[SourceInfo]:
        """Return all sources currently available from this connector."""

    @abstractmethod
    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Fetch and return the content for a single source by ID."""

    @abstractmethod
    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Return sources that changed since *since* (or all if since is None)."""

    # ------------------------------------------------------------------
    # Issue #8144 — HTTP retry with exponential backoff
    # ------------------------------------------------------------------

    @classmethod
    def auth_schema(cls) -> type | None:
        """Return the auth dataclass this connector expects, or None (Issue #8145).

        Override in subclasses to declare the expected credential type:
            return BearerAuth  # from autobot_shared.auth
        """
        return None

    @classmethod
    def output_schema(cls) -> Dict[str, Any]:
        """Return a JSONSchema dict describing ContentResult.metadata shape.

        Issue #8147: Used for validation at ingest time and UI field rendering.
        Default returns an empty dict (no schema → backward compatible).
        """
        return {}

    @property
    def max_concurrency(self) -> int:
        """Max parallel source fetches. Default 1 (sequential, backward compatible).

        Issue #8148: Connectors opt in by overriding this to a value > 1.
        The config field ``max_concurrency`` takes precedence when set.
        """
        cfg_val = self.config.max_concurrency
        return cfg_val if cfg_val is not None else 1

    async def fetch_with_retry(
        self,
        fetch_fn: Callable[[], Awaitable[T]],
        max_attempts: int = 5,
        backoff_base: float = RetryConfig.BACKOFF_BASE,
        retryable_status: tuple = _DEFAULT_RETRYABLE_STATUS,
    ) -> T:
        """Call *fetch_fn* with exponential backoff on transient failures.

        Raises RetryableError (or the original exception) on exhausted attempts.
        Non-retryable exceptions propagate immediately without retrying.

        Args:
            fetch_fn: Zero-argument async callable to retry.
            max_attempts: Total attempts before re-raising the last exception.
            backoff_base: Base for the exponential delay; passed to backoff_time().
            retryable_status: HTTP status codes to treat as transient (informational
                only — actual retry decisions delegate to should_retry()).
        """
        last_exc: Exception = RetryableError("No attempts made")
        for attempt in range(1, max_attempts + 1):
            try:
                return await fetch_fn()
            except Exception as exc:
                if not self.should_retry(exc):
                    raise
                last_exc = exc
                if attempt < max_attempts:
                    delay = self.backoff_time(attempt)
                    self.logger.warning(
                        "Connector %s retry %d/%d after %.1fs: %s",
                        self.config.connector_id,
                        attempt,
                        max_attempts,
                        delay,
                        exc,
                    )
                    await asyncio.sleep(delay)
        raise last_exc

    def should_retry(self, exception: Exception) -> bool:
        """Return True when *exception* represents a transient failure (Issue #8144).

        Override to customise retry decisions.  The default retries on any
        RetryableError; subclasses can widen or narrow the set.
        """
        return isinstance(exception, RetryableError)

    def backoff_time(self, attempt: int) -> float:
        """Return seconds to wait before the *attempt*-th retry (1-indexed, Issue #8144).

        Default: exponential — 1s, 2s, 4s, 8s, … Override for jitter or custom curves.
        """
        return 2.0 ** (attempt - 1)

    # ------------------------------------------------------------------
    # Issue #12659 — Shared file-listing change detection (gdrive/onedrive)
    # ------------------------------------------------------------------

    async def _classify_change(
        self,
        source_id: str,
        last_modified: str,
        since: datetime | None,
    ) -> ChangeInfo | None:
        """Return ChangeInfo when a file is new or was modified after *since*.

        Extracted from gdrive.py/onedrive.py (Issue #12659: byte-identical).
        """
        if since is None:
            return ChangeInfo(
                source_id=source_id,
                change_type="added",
                timestamp=datetime_now(),
                details={"last_modified": last_modified},
                version=last_modified,
            )

        stored_ts = await self._load_ts(source_id)
        if stored_ts is None or last_modified > stored_ts:
            change_type = "added" if stored_ts is None else "modified"
            return ChangeInfo(
                source_id=source_id,
                change_type=change_type,
                timestamp=parse_utc_iso(last_modified) if last_modified else datetime_now(),
                details={"last_modified": last_modified},
                version=last_modified,
            )

        return None

    async def _detect_changes_via_file_listing(self, since: datetime | None) -> List[ChangeInfo]:
        """Shared detect_changes() body for connectors that list files then
        classify each via _classify_change() (Issue #12659: gdrive/onedrive).

        Requires the connector to implement ``_list_all_files()`` returning
        dicts with an ``id`` key, and to set ``_modified_time_field`` to the
        API's per-file last-modified key (e.g. "modifiedTime" for Google
        Drive, "lastModifiedDateTime" for OneDrive/Graph).
        """
        files = await self._list_all_files()
        changes: List[ChangeInfo] = []

        for file_item in files:
            file_id = file_item.get("id", "")
            source_id = "%s:%s:file:%s" % (self.connector_type, self.config.connector_id, file_id)
            last_modified = file_item.get(self._modified_time_field, "")

            change = await self._classify_change(source_id, last_modified, since)
            if change:
                changes.append(change)

        return changes

    # ------------------------------------------------------------------
    # Default implementations — connectors may override
    # ------------------------------------------------------------------

    async def get_status(self) -> ConnectorStatus:
        """Return current health status for this connector."""
        try:
            healthy = await self.test_connection()
        except Exception as exc:
            self.logger.warning("test_connection raised: %s", exc)
            healthy = False

        last_sync_at = self.config.last_sync_at
        last_sync_status = "never" if last_sync_at is None else "success"

        return ConnectorStatus(
            connector_id=self.config.connector_id,
            is_healthy=healthy,
            last_sync_at=last_sync_at,
            last_sync_status=last_sync_status,
            documents_indexed=0,
            last_error=None,
        )

    async def sync(self, incremental: bool = True) -> SyncResult:
        """Run a full sync: detect changes, fetch content, ingest into KB.

        Each source is processed independently so a single failure does not
        abort the rest of the sync.  A listing that was not read to its end
        counts as an error (#24245).  A warning (``result.warnings``) is not one:
        a run whose sources were all stored is a ``success`` (#24294).  On restart after a crash, sources that
        were already successfully processed are skipped via a Redis checkpoint
        (Issue #8146), unless they changed since (#24183).  When ``max_concurrency > 1``, sources are processed
        in parallel via ``asyncio.gather + Semaphore`` (Issue #8148).

        Args:
            incremental: When True, only process sources that changed since
                         ``config.last_sync_at``.  When False, re-process all
                         sources and ignore/clear any existing checkpoint.

        Returns:
            SyncResult with counts and any per-source errors.
        """
        started_at = datetime_now()
        result = SyncResult(
            connector_id=self.config.connector_id,
            started_at=started_at,
            completed_at=None,
            status="failed",
        )

        if not incremental:
            # Full-refresh always ignores and clears any stale checkpoint.
            await self._clear_checkpoint()

        since = self.config.last_sync_at if incremental else None
        job_id = str(uuid.uuid4())

        try:
            already_processed = await self._read_checkpoint()
            if already_processed:
                self.logger.info(
                    "Connector %s resuming from checkpoint (%d sources already processed)",
                    self.config.connector_id,
                    len(already_processed),
                )
                result.resumed_from_checkpoint = True

            with noting_listing_gaps(result.warnings) as gaps:
                changes = await self.detect_changes(since=since)
            result.errors.extend(gaps)
            result.sources_total = len(changes)
            if gaps:  # may last for good, and then no run is a success that would clear the checkpoint
                await self._renew_checkpoint()
            self.logger.info(
                "Connector %s detected %d changes (incremental=%s)",
                self.config.connector_id,
                len(changes),
                incremental,
            )

            await self._write_progress(job_id, started_at, result, "running")
            pending = [c for c in changes if not was_read(c, already_processed)]
            await self._process_pending(pending, result, job_id, started_at)
            if result.errors:
                await self._forget_versionless()

            result.status = "success" if not result.errors else "partial"
            if result.status == "success":
                await self._clear_checkpoint()
        except Exception as exc:
            self.logger.error("Sync failed for connector %s: %s", self.config.connector_id, exc)
            result.errors.append(str(exc))
            result.status = "failed"
            if not isinstance(exc, ConnectorSyncLeaseLost):  # that one was cut off, and is resumed
                await self._forget_versionless()
        finally:
            result.completed_at = datetime_now()
            await self._write_progress(job_id, started_at, result, result.status)

        return result

    async def _write_progress(self, job_id: str, started_at: datetime, result: SyncResult, status: str) -> None:
        """The job state for :meth:`sync`, from the result's own counts."""
        await self._write_job_state(
            job_id=job_id,
            status=status,
            started_at=started_at,
            sources_total=result.sources_total,
            sources_done=result.sources_done,
            sources_failed=result.sources_failed,
        )

    async def _process_pending(
        self, pending: List[ChangeInfo], result: SyncResult, job_id: str, started_at: datetime
    ) -> None:
        """Each change for :meth:`sync`, checkpointed as it lands; a run that lost its lease stops (#20556)."""

        async def run_one(change: ChangeInfo) -> None:
            raise_if_sync_lease_lost()  # before each source, so two runs never overlap
            own = new_tally(self.config.connector_id)  # its errors only: others run beside it (#24183)
            try:
                await self._process_change(change, own)
            finally:
                result.add_counts(own)
            if not own.errors:
                await self._write_checkpoint(change.source_id, change.version)
            await self._write_progress(job_id, started_at, result, "running")

        if self.max_concurrency <= 1:
            for change in pending:
                await run_one(change)
            return
        sem = asyncio.Semaphore(self.max_concurrency)

        async def bounded(change: ChangeInfo) -> None:
            async with sem:
                await run_one(change)

        outcomes = await asyncio.gather(*[bounded(c) for c in pending], return_exceptions=True)
        lost = next((o for o in outcomes if isinstance(o, ConnectorSyncLeaseLost)), None)
        if lost is not None:
            raise lost
        for change, outcome in zip(pending, outcomes):
            if isinstance(outcome, BaseException):  # nothing that ends a source's task is dropped (#24295)
                self.logger.error("Source %s ended with %s", change.source_id, type(outcome).__name__)
                result.errors.append("source_id=%s: ended with %s" % (change.source_id, type(outcome).__name__))
                result.sources_failed += 1

    async def _read_and_store(self, change: ChangeInfo, result: SyncResult) -> bool:
        """Store the source's text; False when it gives none. Its last-modified time is kept after that (#24189)."""
        with ts_only_noted() as noted:
            content = await self.fetch_content(change.source_id)
        if content is None:
            return False
        self._validate_metadata(content, result)
        await self._ingest_content(content)
        result.warnings.extend("source_id=%s: not read: %s" % (change.source_id, part) for part in content.unread)
        for source_id, ts in noted.items():
            await self._store_ts(source_id, ts)
        return True

    async def _process_change(self, change: ChangeInfo, result: SyncResult) -> None:
        """Process a single ChangeInfo entry during sync (Issue #1254: extracted)."""
        try:
            if change.change_type == "deleted":
                result.deleted += 1
                return

            if not await self._read_and_store(change, result):
                self.logger.warning("fetch_content returned None for %s", change.source_id)
                result.errors.append("No content for source_id=%s" % change.source_id)
                result.sources_failed += 1
                return

            if change.change_type == "added":
                result.added += 1
            else:
                result.updated += 1
        except SourceLeftOut as left_out:
            self.logger.warning("Source %s is left out: %s", change.source_id, left_out)
            result.sources_left_out += 1
        except asyncio.CancelledError:
            honour_pending_cancellation()  # the run itself is stopped; else only this source's work was (#24295)
            self.logger.error("The work on source %s was cancelled", change.source_id)
            result.errors.append("source_id=%s: its work was cancelled" % change.source_id)
            result.sources_failed += 1
        except Exception as exc:
            self.logger.error("Error processing source %s: %s", change.source_id, exc)
            result.errors.append("source_id=%s: %s" % (change.source_id, exc))
            result.sources_failed += 1
        finally:
            result.sources_done += 1

    def _validate_metadata(self, content: ContentResult, result: SyncResult) -> None:
        """Validate content.metadata against output_schema() if one is declared.

        Issue #8147: Soft validation — logs a warning and appends to
        result.warnings but does NOT abort ingestion (#24294).
        """
        schema = self.output_schema()
        if not schema:
            return

        required = schema.get("required", [])
        props = schema.get("properties", {})

        missing = [k for k in required if k not in content.metadata]
        if missing:
            msg = "source_id=%s: metadata missing required fields %s" % (content.source_id, missing)
            self.logger.warning("Output schema violation: %s", msg)
            result.warnings.append(msg)

        for key, prop_schema in props.items():
            if key not in content.metadata:
                continue
            expected_type = prop_schema.get("type")
            if expected_type is None:
                continue
            _TYPE_MAP: Dict[str, type] = {
                "string": str,
                "integer": int,
                "number": (int, float),
                "boolean": bool,
                "array": list,
                "object": dict,
            }
            py_type = _TYPE_MAP.get(expected_type)
            if py_type and not isinstance(content.metadata[key], py_type):
                msg = "source_id=%s: metadata field '%s' expected %s, got %s" % (
                    content.source_id,
                    key,
                    expected_type,
                    type(content.metadata[key]).__name__,
                )
                self.logger.warning("Output schema type mismatch: %s", msg)
                result.warnings.append(msg)

    async def _ingest_content(self, content: ContentResult) -> str | None:
        """Store fetched content in the knowledge base (Issue #1254: extracted).

        Uses the global KB singleton so the connector does not need a direct
        reference to the KnowledgeBase instance at construction time.
        """
        from knowledge import get_knowledge_base

        kb = await get_knowledge_base()
        ingest_metadata = {
            **content.metadata,
            "source_type": CONNECTOR_SOURCE_TYPE,
            "source_connector_id": self.config.connector_id,
            "connector_type": self.connector_type,
            "source_id": content.source_id,
            "content_type": content.content_type,
            "verification_status": self.config.verification_mode,
        }
        if not (text := content.content).strip():
            self.logger.debug("Skipping empty content for source %s", content.source_id)
            return "empty"
        with writing_for(ingest_metadata, content.source_id) as fact_id:  # #16693 / #18122: owner and id
            await leave_out_key_material(text, content.source_id, ingest_metadata)  # as it is stored (#24296)
            stored = await kb.store_fact(text, ingest_metadata, fact_id=fact_id)
            await settle_stored_source(kb, fact_id, stored, content.source_id)
        self.logger.debug("Ingested source %s into KB (connector=%s)", content.source_id, self.config.connector_id)
        return stored.get("status")

    # ------------------------------------------------------------------
    # Job state helpers (Issue #8149)
    # ------------------------------------------------------------------

    def _job_redis_key(self) -> str:
        return job_key(self.config.connector_id)

    async def _write_job_state(
        self,
        job_id: str,
        status: str,
        started_at: datetime,
        sources_total: int,
        sources_done: int,
        sources_failed: int,
    ) -> None:
        """Write current job state to Redis with a 24h TTL."""
        from autobot_shared.leader_lease import worker_identity
        from autobot_shared.redis_client import get_async_redis_client

        redis = await get_async_redis_client(database="knowledge")
        if redis is None:
            return
        try:
            state = json.dumps(
                {
                    "job_id": job_id,
                    "started_at": started_at.isoformat(),
                    "status": status,
                    "sources_total": sources_total,
                    "sources_done": sources_done,
                    "sources_failed": sources_failed,
                    "worker_id": worker_identity(),
                    "last_updated": datetime_now().isoformat(),
                },
                ensure_ascii=False,
            )
            await redis.set(self._job_redis_key(), state, ex=_JOB_TTL_S)
        except Exception as exc:
            self.logger.debug("Job state write failed (non-critical): %s", exc)


# Egress policies live in ``egress.py`` (#17576) and are re-exported here so the
# connectors importing them from this module keep working.
from knowledge.connectors.egress import (  # noqa: E402,F401
    CONTENT_URL_EGRESS,
    VENDOR_API_EGRESS,
    instance_host_egress,
)
