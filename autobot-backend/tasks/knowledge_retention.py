# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Celery beat task: knowledge-base entry retention cleanup (GH#8995).

Removes KB facts (Redis ``fact:*`` hashes) older than the configured TTL.
Delegates actual deletion to KnowledgeBase.delete_fact so all vector/BM25
index side-effects are applied correctly.

Safe defaults: period=0 → task is a no-op.  Nothing is deleted unless
AUTOBOT_KB_RETENTION_DAYS is set to a positive integer.
"""

from datetime import datetime, timezone
from typing import Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_stream import is_fact_key, is_retention_exempt, retention_exemption_rules
from services.audit.audit import AuditCategory
from tasks.retention_audit import emit_deletion_audit
from tasks.retention_failure import fail_on_errors

logger = get_logger(__name__)

# Module-level constant — reads env at import time (cache.py pattern)
_KB_RETENTION_DAYS = ssot_config.kb_retention_days

_FACT_PATTERN = "fact:*"
_FACT_FIELDS = ["timestamp", "metadata"]


def _hmget_or_error(redis_client, key):
    """One fact's fields, or the decode error that makes it a skipped fact."""
    try:
        return redis_client.hmget(key, _FACT_FIELDS)
    except UnicodeDecodeError as exc:
        return exc


def _read_fact_fields(redis_client, keys: list) -> list:
    """The retention fields of one SCAN page in one round trip; a failed key yields its error."""
    pipe = redis_client.pipeline(transaction=False)
    for key in keys:
        pipe.hmget(key, _FACT_FIELDS)
    try:
        return pipe.execute(raise_on_error=False)
    except UnicodeDecodeError:  # one undecodable value must not lose the page
        return [_hmget_or_error(redis_client, key) for key in keys]


def _expired_age(fields, cutoff: datetime) -> int | None:
    """Age in days when the fact is to be removed, else None; raises when it has no readable timestamp."""
    if isinstance(fields, Exception):
        raise fields
    raw_ts, metadata = fields
    if not raw_ts:
        raise ValueError("no timestamp")
    fact_ts = datetime.fromisoformat(decode_redis_value(raw_ts))
    if fact_ts.tzinfo is None:
        fact_ts = fact_ts.replace(tzinfo=timezone.utc)
    if fact_ts >= cutoff or is_retention_exempt(metadata):  # Claude-memory and synced facts are kept (2026-11-27)
        return None
    return (datetime.now(timezone.utc) - fact_ts).days


def _collect_expired_facts(redis_client, cutoff: datetime) -> Tuple[List[Tuple[str, int]], int]:
    """Scan fact hashes; return ``(fact_id, age_days)`` older than *cutoff* and the skipped count."""
    skipped = 0
    retention_exemption_rules()  # outside the per-fact try: an unloadable exemption rule aborts the run, never deletes
    # Collect candidate fact IDs first (avoid mutating while scanning)
    candidates: List[Tuple[str, int]] = []
    cursor: int = 0
    while True:
        cursor, keys = redis_client.scan(cursor, match=_FACT_PATTERN, count=200)
        # only fact hashes, not the other fact: key families
        facts = [key for key in keys if is_fact_key(decode_redis_value(key))]
        for key, fields in zip(facts, _read_fact_fields(redis_client, facts) if facts else []):
            key_str = decode_redis_value(key)
            try:
                age_days = _expired_age(fields, cutoff)
                if age_days is not None:
                    candidates.append((key_str.split(":", 1)[1], age_days))
            except Exception as exc:
                skipped += 1
                logger.debug("Skipping %s — cannot parse timestamp: %s", key_str, exc)
        if cursor == 0:
            break
    return candidates, skipped


async def _delete_expired_fact(kb, fact_id: str, age_days: int, retention_days: int) -> str:
    """``deleted``, ``skipped`` (already gone: idempotent) or ``error``.

    ``error`` keeps the fact, e.g. when its vector delete failed (#21261).
    """
    result = await kb.delete_fact(fact_id, _skip_bm25_refresh=True)
    if result.get("status") == "success":
        emit_deletion_audit(
            fact_id, "kb_entry", {"age_days": age_days, "retention_days": retention_days}, AuditCategory.KNOWLEDGE
        )
        logger.debug("Deleted KB fact %s (age=%dd)", fact_id, age_days)
        return "deleted"
    if result.get("message") == FACT_NOT_FOUND:
        return "skipped"
    logger.warning("KB retention could not delete fact %s: %s", fact_id, result.get("message"))
    return "error"


async def _async_cleanup_expired_kb_entries(retention_days: int, dry_run: bool = False) -> Dict[str, int]:
    """Remove KB facts older than retention_days.

    Uses KnowledgeBase.delete_fact so vector index side-effects are applied.
    Idempotent: facts already deleted are silently skipped.
    """
    if retention_days <= 0:
        logger.info("KB retention disabled (retention_days=%d), skipping.", retention_days)
        return {"deleted_entries": 0, "skipped": 0, "errors": 0}

    from autobot_shared.redis_client import get_redis_client
    from knowledge import get_knowledge_base

    redis_client = get_redis_client()
    if not redis_client:
        logger.warning("Redis client unavailable — skipping KB retention cleanup.")
        return {"deleted_entries": 0, "skipped": 0, "errors": 0}

    # Compute cutoff as ISO timestamp string for comparison
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)

    deleted_entries = 0
    errors = 0

    try:
        candidates, skipped = _collect_expired_facts(redis_client, cutoff)
    except ImportError:
        logger.error(
            "KB retention aborted: the Claude-memory/connector exemption rules could not be loaded; no deletes."
        )
        return {"deleted_entries": 0, "skipped": 0, "errors": 1}

    if not candidates:
        logger.info("KB retention: no entries older than %d days found.", retention_days)
        return {"deleted_entries": 0, "skipped": skipped, "errors": 0}

    kb = await get_knowledge_base()

    for fact_id, age_days in candidates:
        try:
            if dry_run:
                logger.info("[DRY RUN] Would delete KB fact %s (age=%dd)", fact_id, age_days)
                deleted_entries += 1
            else:
                outcome = await _delete_expired_fact(kb, fact_id, age_days, retention_days)
                deleted_entries += outcome == "deleted"
                skipped += outcome == "skipped"
                errors += outcome == "error"
        except Exception as exc:
            errors += 1
            logger.error("Error deleting KB fact %s: %s", fact_id, exc)

    # Trigger BM25 refresh once after bulk delete
    if deleted_entries and not dry_run:
        try:
            kb._schedule_bm25_refresh()
        except Exception:
            pass

    logger.info(
        "KB retention: deleted_entries=%d skipped=%d errors=%d retention_days=%d dry_run=%s",
        deleted_entries,
        skipped,
        errors,
        retention_days,
        dry_run,
    )
    return {"deleted_entries": deleted_entries, "skipped": skipped, "errors": errors}


@celery_app.task(bind=True, name="tasks.cleanup_expired_kb_entries")
def cleanup_expired_kb_entries(self, retention_days: int = None, dry_run: bool = False) -> Dict[str, int]:
    """Remove knowledge-base entries older than retention_days (GH#8995).

    retention_days defaults to AUTOBOT_KB_RETENTION_DAYS (0 = disabled).
    dry_run=True logs what would be deleted without making changes.
    """
    if retention_days is None:
        retention_days = _KB_RETENTION_DAYS
    return fail_on_errors(run_in_worker_loop(_async_cleanup_expired_kb_entries(retention_days, dry_run)))
