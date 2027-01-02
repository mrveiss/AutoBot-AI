# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Celery beat task: knowledge-base entry retention cleanup (GH#8995).

Removes KB facts (Redis ``fact:*`` hashes) older than the configured TTL.
Deletes by ``delete_facts_still_judged``: each entry is judged again right before its
delete, and a held or exempt one is kept.

Safe defaults: period=0 → task is a no-op.  Nothing is deleted unless
AUTOBOT_KB_RETENTION_DAYS is set to a positive integer.
"""

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app
from knowledge.cleanup_rules import is_kept, stored_metadata
from knowledge.fact_delete import delete_facts_still_judged
from knowledge.fact_stream import is_fact_key, retention_exemption_rules
from services.audit.audit import AuditCategory
from tasks.retention_audit import emit_deletion_audit
from tasks.retention_failure import fail_on_errors

logger = get_logger(__name__)

# Module-level constant — reads env at import time (cache.py pattern)
_KB_RETENTION_DAYS = ssot_config.kb_retention_days

_FACT_PATTERN = "fact:*"


def _is_before(timestamp: str, cutoff: datetime) -> bool:
    """Whether the ISO *timestamp* lies before *cutoff*; a time without a zone is UTC. Raises on anything else."""
    when = datetime.fromisoformat(timestamp)
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) < cutoff


def _expiry_judge(redis_client, cutoff: datetime):
    """Whether an entry still expires, as it stands now: every time it states is before *cutoff*, and not kept."""

    def _judged(fact_id: str, raw_metadata: str) -> bool:
        metadata = stored_metadata(raw_metadata)
        if metadata is None or is_kept(metadata):
            return False
        stated = decode_redis_value(redis_client.hget(f"fact:{fact_id}", "timestamp"))
        recorded = metadata.get("timestamp")
        try:
            return bool(stated) and all(_is_before(value, cutoff) for value in (stated, recorded) if value)
        except (TypeError, ValueError):
            return False

    return _judged


def _collect_expired_facts(redis_client, cutoff: datetime) -> Tuple[List[Tuple[str, int]], int]:
    """Scan fact hashes; return ``(fact_id, age_days)`` older than *cutoff* and the skipped count."""
    skipped = 0
    retention_exemption_rules()  # outside the per-fact try: an unloadable exemption rule aborts the run, never deletes
    # Collect candidate fact IDs first (avoid mutating while scanning)
    candidates: List[Tuple[str, int]] = []
    cursor: int = 0
    while True:
        cursor, keys = redis_client.scan(cursor, match=_FACT_PATTERN, count=200)
        for key in keys:
            key_str = decode_redis_value(key)
            if not is_fact_key(key_str):  # only fact hashes, not the other fact: key families
                continue
            fact_id = key_str.split(":", 1)[1]
            try:
                raw_ts = redis_client.hget(key, "timestamp")
                if not raw_ts:
                    skipped += 1
                    continue
                ts_str = decode_redis_value(raw_ts)
                fact_ts = datetime.fromisoformat(ts_str)
                if fact_ts.tzinfo is None:
                    fact_ts = fact_ts.replace(tzinfo=timezone.utc)
                if fact_ts >= cutoff:
                    continue
                metadata = stored_metadata(redis_client.hget(key, "metadata"))
                if metadata is None:
                    skipped += 1  # what cannot be read cannot be judged: the entry stays
                    continue
                if is_kept(metadata):
                    continue  # held, or a Claude-memory or connector-synced fact (owner decision 2026-11-27)
                age_days = (datetime.now(timezone.utc) - fact_ts).days
                candidates.append((fact_id, age_days))
            except Exception as exc:
                skipped += 1
                logger.debug("Skipping %s — cannot parse timestamp: %s", key_str, exc)
        if cursor == 0:
            break
    return candidates, skipped


async def _delete_expired_fact(kb, fact_id: str, age_days: int, retention_days: int) -> str:
    """``deleted``, ``skipped`` (gone, changed or held by now) or ``error``.

    ``error`` keeps the fact, e.g. when its vector delete failed (#21261) or another change holds it.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removal = await delete_facts_still_judged(kb, [fact_id], _expiry_judge(kb.redis_client, cutoff))
    if removal.deleted:
        emit_deletion_audit(
            fact_id, "kb_entry", {"age_days": age_days, "retention_days": retention_days}, AuditCategory.KNOWLEDGE
        )
        logger.debug("Deleted KB fact %s (age=%dd)", fact_id, age_days)
        return "deleted"
    if not (removal.not_deleted or removal.incomplete):
        return "skipped"
    logger.warning("KB retention could not delete fact %s completely", fact_id)
    return "error"


async def _async_cleanup_expired_kb_entries(retention_days: int, dry_run: bool = False) -> Dict[str, int]:
    """Remove KB facts older than retention_days.

    Uses the one delete, so vector index side-effects are applied.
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
