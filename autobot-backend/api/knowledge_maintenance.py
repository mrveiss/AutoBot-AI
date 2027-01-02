# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge Base Maintenance API endpoints for bulk operations and cleanup.

This module contains maintenance and bulk operation endpoints extracted from knowledge.py
as part of Issue #185 - splitting oversized files.

Includes:
- Deduplication (simple and advanced)
- Bulk operations (delete, update category)
- Orphaned fact management
- Export/Import functionality
- Knowledge base cleanup
- Host change scanning
"""

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path as PathLib

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Request

from api.knowledge_error_mapping import raise_fact_error, raise_if_fact_refused
from api.knowledge_lint_chunks import _fetch_all_chunks  # noqa: F401 -- stays importable from here (#16707)
from api.knowledge_projection_repair import router as projection_repair_router
from api.quarantine_read_audit import audit_admin_quarantine_read, request_actor, request_person
from api.schemas_knowledge import (
    BackupRequest,
    BulkCategoryUpdateRequest,
    BulkDeleteRequest,
    CleanupRequest,
    DeduplicationRequest,
    DeleteBackupRequest,
    ExportRequest,
    ImportRequest,
    RestoreRequest,
    ScanHostChangesRequest,
    UpdateFactRequest,
)
from api.schemas_knowledge_repair import DuplicateCleanupResponse, OrphanCleanupResponse
from auth_middleware import check_admin_permission, get_auth_middleware
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from constants.path_constants import PATH
from constants.threshold_constants import CategoryDefaults, QueryDefaults
from knowledge.cleanup_rules import (
    base_unreadable,
    delete_duplicates,
    documented_path,
    duplicate_groups,
    file_is_gone,
    is_kept,
    parsed_metadata,
)
from knowledge.doc_orphans import ROOT_UNREADABLE_REASON
from knowledge.fact_delete import FACT_NOT_FOUND, CleanupTally, delete_facts_still_judged
from knowledge.fact_repair import set_digest
from knowledge.fact_stream import scan_fact_keys
from knowledge.ingestion_visibility import INGESTED_DOCUMENT_VISIBILITY
from knowledge.organization_write import organization_checked_writes, require_writable_ownership
from knowledge.schemas import (
    BulkCategoryUpdateResponse,
    BulkDeleteResponse,
    CleanupKnowledgeBaseResponse,
    CleanupSessionOrphansResponse,
    CreateBackupResponse,
    DataQualityMetricsResponse,
    DeleteBackupResponse,
    DeleteFactResponse,
    ExportKnowledgeResponse,
    FindDuplicatesResponse,
    FindOrphanedFactsResponse,
    FindSessionOrphansResponse,
    GetLintReportResponse,
    HealthDashboardResponse,
    ImportKnowledgeResponse,
    ListBackupsResponse,
    RestoreBackupResponse,
    ScanHostChangesResponse,
    ScanUnimportedFilesResponse,
    StartLintResponse,
    SynthesisLogResponse,
    UpdateFactResponse,
)
from knowledge.search_filters import parse_fact_metadata
from knowledge.source_file import FILE_MISSING, NOT_A_FILE, source_file_state
from knowledge.write_scope import RESERVED_CATEGORY
from knowledge_factory import get_or_create_knowledge_base
from services.knowledge.contradiction_detector import ContradictionDetector, generate_job_id, load_report, store_report
from services.knowledge.stats_service import fetch_kb_core_stats  # Issue #11554 canonical stats
from services.knowledge.synthesis_provenance import SynthesisProvenanceLog
from services.man_page_store import store_page_document

logger = get_logger(__name__)

router = APIRouter(tags=["knowledge_maintenance"])
router.include_router(projection_repair_router)  # #24338


def _process_fact_metadata(metadata_str, fact_key, created_at) -> dict | None:
    """Process fact metadata and extract grouping info (Issue #315: extracted).

    Returns:
        Dict with fact info if valid, None if invalid
    """
    # Decode key if it's bytes
    fact_key = decode_redis_value(fact_key)

    if not metadata_str:
        return None

    metadata = parse_fact_metadata(fact_key, metadata_str, strict=True)  # #18220: a bad fact is skipped
    if metadata is None:
        return None
    return {
        "fact_id": metadata.get("fact_id", fact_key.split(":")[1]),
        "fact_key": fact_key,
        "created_at": created_at or "1970-01-01T00:00:00",
        "category": metadata.get("category", CategoryDefaults.UNKNOWN),
        "title": metadata.get("title", "unknown"),
    }


# ===== DEDUPLICATION ENDPOINTS =====


def _duplicate_report(copies: list) -> dict:
    """One group of copies for the answer: the kept entry and those that would go."""
    kept, *rest = copies
    info = _process_fact_metadata(json.dumps(kept.metadata), f"fact:{kept.fact_id}", kept.created_at.isoformat())
    return {
        "category": info["category"],
        "title": info["title"],
        "total_copies": len(copies),
        "kept_fact_id": kept.fact_id,
        "kept_created_at": info["created_at"],
        "removed_count": len(rest),
        "removed_fact_ids": [copy.fact_id for copy in rest],
    }


@router.post("/deduplicate", response_model=DuplicateCleanupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="deduplicate_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def deduplicate_facts(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    dry_run: bool = True,
    confirm_count: int | None = None,
    confirm_digest: str | None = None,
):
    """
    Remove copies of one text, keeping the oldest (``knowledge.cleanup_rules`` says what a copy is).

    Issue #744: Requires admin authentication.

    Args:
        dry_run: If True, only report duplicates without deleting (default: True)
        confirm_count: The number of entries to delete, as the call without it answered.
        confirm_digest: The digest that call answered with the number. Nothing is deleted until both name the
            entries as they are now.

    Returns:
        Report of duplicates found and removed
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    logger.info("Starting deduplication scan (dry_run=%s)...", dry_run)
    total_facts, unique, groups = await duplicate_groups(kb)
    ids = [copy.fact_id for copies in groups for copy in copies[1:]]
    digest = set_digest(ids)
    confirmed = not dry_run and (confirm_count, confirm_digest) == (len(ids), digest)
    removal = await delete_duplicates(kb, groups) if confirmed else CleanupTally(0, [], [])

    return {
        "status": "success",
        "dry_run": dry_run,
        "total_facts_scanned": total_facts,
        "unique_combinations": unique,
        "duplicate_groups_found": len(groups),
        "total_duplicates": len(ids),
        "deleted_count": removal.deleted,
        "not_deleted": removal.not_deleted,
        "incomplete": removal.incomplete,
        "awaiting_confirmation": 0 if confirmed else len(ids),
        "awaiting_digest": digest if ids and not confirmed else None,
        "duplicates": [_duplicate_report(copies) for copies in groups],
    }


@router.post("/deduplicate/advanced", response_model=FindDuplicatesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="find_duplicates",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def find_duplicates(
    admin_check: bool = Depends(check_admin_permission),
    request: DeduplicationRequest = None,
    req: Request = None,
):
    """
    Find duplicate or near-duplicate facts in the knowledge base.

    Issue #79: Bulk Operations - Deduplication
    Issue #744: Requires admin authentication.

    Request body:
    - similarity_threshold: Threshold for near-duplicates (0.5-1.0, default: 0.95)
    - dry_run: Only report duplicates (default: True)
    - keep_strategy: "newest", "oldest", or "longest" (default: "newest")
    - category: Limit to specific category (optional)
    - max_comparisons: Maximum comparisons to prevent timeout (default: 10000)

    Returns:
    - success: Boolean status
    - total_facts_scanned: Number of facts scanned
    - exact_duplicates: Count of exact duplicates
    - near_duplicates: Count of near-duplicates
    - total_duplicates: Total duplicate pairs found
    - duplicates: List of duplicate pairs with similarity scores
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(
        f"Deduplication request: threshold={request.similarity_threshold}, "
        f"use_embeddings={request.use_embeddings}, "
        f"dry_run={request.dry_run}, category={request.category}"
    )

    result = await kb.find_duplicates(
        similarity_threshold=request.similarity_threshold,
        use_embeddings=request.use_embeddings,
        category=request.category,
        max_results=request.max_results,
    )

    return result


# ===== DATA QUALITY METRICS (Issue #418) =====


@router.get("/quality", response_model=DataQualityMetricsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_data_quality_metrics",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def get_data_quality_metrics(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
):
    """
    Get comprehensive data quality metrics for the knowledge base.

    Issue #418: Data quality metrics and health dashboard.
    Issue #744: Requires admin authentication.

    Returns comprehensive quality analysis including:
    - Overall quality score (0-100)
    - Dimension scores:
      - Completeness: How complete is the metadata
      - Consistency: How consistent is the data format
      - Freshness: How recent is the data
      - Uniqueness: How unique is the data (duplicates)
      - Validity: Is the data valid and well-formed
    - Issues: Specific problems found with severity levels
    - Recommendations: Suggested actions to improve quality

    Returns:
    - status: success or error
    - overall_score: Weighted quality score (0-100)
    - dimensions: Per-dimension scores and details
    - summary: Quick overview of issues
    - issues: List of specific problems found
    - recommendations: Actions to improve quality
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info("Data quality metrics requested")

    result = await kb.get_data_quality_metrics()

    return result


def _determine_health_status(stats: dict, quality: dict) -> str:
    """
    Determine overall health status from stats and quality metrics. Issue #620.

    Args:
        stats: Knowledge base statistics dict
        quality: Data quality metrics dict

    Returns:
        Health status string: "healthy", "warning", "degraded", or "error"
    """
    if stats.get("status") == "error":
        return "error"

    overall_score = quality.get("overall_score", 0)  # none when the read failed
    if overall_score < 50:
        return "degraded"
    if overall_score < 70:
        return "warning"
    return "healthy"


def _build_stats_summary(stats: dict) -> dict:
    """
    Build stats summary dict from raw stats. Issue #620.

    Args:
        stats: Raw knowledge base statistics

    Returns:
        Formatted stats summary dict
    """
    return {
        "total_facts": stats.get("total_facts", 0),
        "total_vectors": stats.get("total_vectors", 0),
        "db_size": stats.get("db_size", 0),
        "categories": len(stats.get("categories", [])),
        "embedding_cache": stats.get("embedding_cache", {}),
    }


def _build_quality_summary(quality: dict) -> dict:
    """Build quality summary dict from raw quality metrics. Issue #620.

    Args:
        quality: Raw data quality metrics

    Returns:
        Formatted quality summary dict
    """
    return {
        "overall_score": quality.get("overall_score", 0),
        "dimensions": {dim: data.get("score", 0) for dim, data in quality.get("dimensions", {}).items()},
        "critical_issues": quality.get("summary", {}).get("critical_issues", 0),
        "warnings": quality.get("summary", {}).get("warnings", 0),
        "private_without_owner": quality.get("summary", {}).get("private_without_owner", {}).get("total", 0),
    }


@router.get("/health/dashboard", response_model=HealthDashboardResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_health_dashboard",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def get_health_dashboard(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
):
    """
    Get a combined health dashboard with stats and quality metrics.

    Issue #418: Health dashboard endpoint.
    Issue #620: Refactored using Extract Method pattern.
    Issue #744: Requires admin authentication.

    Returns:
    - status: Overall system status
    - stats: Knowledge base statistics
    - quality: Data quality metrics summary
    - last_updated: Dashboard generation timestamp
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info("Health dashboard requested")

    # Issue #11554: fetch stats via canonical shared function to prevent drift
    # with GET /api/knowledge_base/stats which uses the same source.
    stats, quality = await asyncio.gather(
        fetch_kb_core_stats(kb),
        kb.get_data_quality_metrics(),
    )

    return {
        "status": _determine_health_status(stats, quality),
        "last_updated": datetime.now(tz=timezone.utc).isoformat(),
        "stats": _build_stats_summary(stats),
        "quality": _build_quality_summary(quality) if quality.get("status") != "error" else None,
        "top_recommendations": quality.get("recommendations", [])[:3],
    }


# ===== HOST CHANGE SCANNING =====


def _create_vectorization_result() -> dict:
    """The empty result of a vectorization run (#281)."""
    return {
        "attempted": 0,
        "successful": 0,
        "kept": 0,  # a person's text stayed: nothing was written
        "failed": 0,
        "skipped": 0,
        "details": [],
    }


def _add_vectorization_detail(results: dict, doc_id: str, command: str, status: str, **kwargs) -> None:
    """Add one detail entry (#620): *status* is skipped, failed, success, kept or error."""
    detail = {"doc_id": doc_id, "command": command, "status": status}
    detail.update(kwargs)
    results["details"].append(detail)


def _build_document_metadata(doc_change: dict, machine_id: str, content_size: int) -> dict:
    """Metadata for a man page synced from a machine (#620): an ingested document, so SYSTEM (#16693)."""
    return {
        "category": "system/manpages",
        "title": f"man {doc_change.get('command')}",
        "command": doc_change.get("command"),
        "machine_id": machine_id,
        "file_path": doc_change.get("file_path"),
        "document_id": doc_change.get("document_id"),
        "change_type": doc_change.get("change_type"),
        "content_size": content_size,
        "visibility": INGESTED_DOCUMENT_VISIBILITY,
    }


async def _vectorize_single_document(kb, scanner, doc_change: dict, machine_id: str, results: dict) -> None:
    """
    Vectorize a single document and update results.

    Issue #281: Originally extracted from larger function.
    Issue #620: Further refactored with helper methods.
    """
    results["attempted"] += 1

    command = doc_change.get("command")
    file_path = doc_change.get("file_path")
    doc_id = doc_change.get("document_id")

    if not file_path or not command:
        results["skipped"] += 1
        _add_vectorization_detail(results, doc_id, command, "skipped", reason="Missing file_path or command")
        return

    try:
        content = await asyncio.to_thread(scanner.read_man_page_content, file_path, command)  # may run ``man``

        if not content or len(content.strip()) < 10:
            results["failed"] += 1
            reason = "Could not read the page" if content is None else "Empty or too short content"
            _add_vectorization_detail(results, doc_id, command, "failed", reason=reason)
            if content is not None:  # a failed read is tried again
                await asyncio.to_thread(scanner.record_without_text, doc_change)
            return

        metadata = _build_document_metadata(doc_change, machine_id, len(content))

        kb_result = await store_page_document(kb, content, metadata, doc_id)

        if kb_result.get("status") in ("success", "duplicate", "kept"):  # held: this text, or a person's
            await asyncio.to_thread(scanner.record_stored, [doc_change])  # only now seen (#24106)
            kept = kb_result["status"] == "kept"
            results["kept" if kept else "successful"] += 1
            detail = "kept" if kept else "success"
            _add_vectorization_detail(results, doc_id, command, detail, fact_id=kb_result.get("fact_id"))
        else:
            results["failed"] += 1
            _add_vectorization_detail(
                results,
                doc_id,
                command,
                "failed",
                reason=kb_result.get("message", "Unknown error"),
            )

    except Exception as e:
        logger.error("Vectorization failed for %s: %s", command, e)
        results["failed"] += 1
        _add_vectorization_detail(results, doc_id, command, "error", reason="Internal server error")


async def _process_vectorization(kb, scanner, result: dict, machine_id: str) -> dict:
    """Process vectorization for added/updated documents (Issue #281: extracted)."""
    vectorization_results = _create_vectorization_result()

    documents_to_vectorize = result["changes"]["added"] + result["changes"]["updated"]

    for doc_change in documents_to_vectorize:
        await _vectorize_single_document(kb, scanner, doc_change, machine_id, vectorization_results)

    logger.info(
        f"Vectorization completed: "
        f"{vectorization_results['successful']}/{vectorization_results['attempted']} successful"
    )

    return vectorization_results


def _extract_scan_params(request_data: ScanHostChangesRequest) -> tuple:
    """
    Extract and return scan parameters from request. Issue #620.

    Args:
        request_data: The scan host changes request

    Returns:
        Tuple of (machine_id, force, scan_type, auto_vectorize)
    """
    return (
        request_data.machine_id,
        request_data.force,
        request_data.scan_type,
        request_data.auto_vectorize,
    )


def _perform_fast_scan(redis_client, machine_id: str, scan_type: str, force: bool) -> tuple:
    """
    Initialize scanner and perform fast document scan. Issue #620.

    Args:
        redis_client: Redis client instance
        machine_id: Machine identifier
        scan_type: Type of scan to perform
        force: Whether to force rescan

    Returns:
        Tuple of (scanner instance, scan result dict)
    """
    from services.fast_document_scanner import FastDocumentScanner

    scanner = FastDocumentScanner(redis_client)
    result = scanner.scan_for_changes(
        machine_id=machine_id,
        scan_type=scan_type,
        limit=100,
        force=force,
    )
    return scanner, result


@router.post("/scan_host_changes", response_model=ScanHostChangesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="scan_host_changes",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def scan_host_changes(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    request_data: ScanHostChangesRequest = None,
):
    """
    ULTRA-FAST document change scanner using file metadata.

    Issue #281: Refactored from 162 lines to use extracted helper methods.
    Issue #620: Further refactored with Extract Method pattern.
    Issue #744: Requires admin authentication.

    Performance: ~0.5 seconds for 10,000 documents (100x faster than subprocess approach)

    Args:
        request_data: Scan configuration with machine_id, force, and scan_type

    Returns:
        Dictionary with change detection results
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    machine_id, force, scan_type, auto_vectorize = _extract_scan_params(request_data)

    logger.info(f"Fast scan starting for {machine_id} (type={scan_type}, auto_vectorize={auto_vectorize})")

    scanner, result = await asyncio.to_thread(_perform_fast_scan, kb.redis_client, machine_id, scan_type, force)

    if auto_vectorize:
        result["vectorization"] = await _process_vectorization(kb, scanner, result, machine_id)

    return result


# ===== ORPHANED FACTS MANAGEMENT =====


def _check_orphaned_fact(key: str, metadata_str) -> tuple:
    """
    Check if a documentation entry is orphaned (its file doesn't exist).

    Returns:
        Tuple of (is_file_based: bool, is_orphaned: bool, orphan_info: dict or None)
    """
    if not metadata_str:
        return False, False, None

    metadata = parse_fact_metadata(decode_redis_value(key), metadata_str, strict=True)  # #18220
    if metadata is None:
        return False, False, None

    file_path = documented_path(metadata)  # only what the documentation indexer stamped is judged
    if file_path is None:
        return False, False, None

    # #24433: one rule, and the indexer names a file relative to the project root.
    state = source_file_state(file_path, PATH.PROJECT_ROOT)
    if state != FILE_MISSING:
        return state != NOT_A_FILE, False, None
    return (
        True,
        True,
        {
            "fact_id": metadata.get("fact_id"),
            "fact_key": key,
            "title": metadata.get("title", "Unknown"),
            "category": metadata.get("category", "Unknown"),
            "file_path": file_path,
            "source": metadata.get("source", "Unknown"),
        },
    )


def _process_orphan_batch(keys: list, results: list) -> tuple:
    """
    Process a batch of facts and identify orphans.

    Returns:
        Tuple of (file_based_count, orphaned_facts_list)
    """
    file_based_count = 0
    orphaned_facts = []

    for key, metadata_str in zip(keys, results):
        key = decode_redis_value(key)
        is_file_based, is_orphan, orphan_info = _check_orphaned_fact(key, metadata_str)

        if is_file_based:
            file_based_count += 1
        if is_orphan and orphan_info:
            orphaned_facts.append(orphan_info)

    return file_based_count, orphaned_facts


def _scan_redis_for_orphans(redis_client) -> tuple:
    """
    Scan Redis for orphaned facts (file-based facts with missing source files). Issue #620.

    Args:
        redis_client: Redis client instance

    Returns:
        Tuple of (total_checked, orphaned_facts_list)
    """
    orphaned_facts = []
    cursor = 0
    total_checked = 0

    while True:
        cursor, keys = scan_fact_keys(redis_client, cursor, 100)
        if not keys:
            if cursor == 0:
                break
            continue

        pipe = redis_client.pipeline()
        for key in keys:
            pipe.hget(key, "metadata")
        results = pipe.execute()

        batch_checked, batch_orphans = _process_orphan_batch(keys, results)
        total_checked += batch_checked
        orphaned_facts.extend(batch_orphans)

        if cursor == 0:
            break

    return total_checked, orphaned_facts


def _build_orphan_response(total_checked: int, orphaned_facts: list) -> dict:
    """
    Build the response dict for orphan finding operations. Issue #620.

    Args:
        total_checked: Number of facts checked
        orphaned_facts: List of orphaned facts

    Returns:
        Response dict with status and orphan info
    """
    ids = [orphan["fact_key"].removeprefix("fact:") for orphan in orphaned_facts]
    return {
        "status": "success",
        "total_facts_checked": total_checked,
        "orphaned_count": len(orphaned_facts),
        "orphaned_facts": orphaned_facts,
        "awaiting_confirmation": len(ids),  # what DELETE /orphans asks to be named
        "awaiting_digest": set_digest(ids) if ids else None,
    }


def _stopped_orphan_response() -> dict:
    """Nothing was judged: the documentation base cannot be read, so no file can be called missing."""
    return {
        "status": "stopped",
        "reason": ROOT_UNREADABLE_REASON,
        "total_facts_checked": 0,
        "orphaned_count": 0,
        "orphaned_facts": [],
    }


@router.get("/orphans", response_model=FindOrphanedFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="find_orphaned_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def find_orphaned_facts(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
):
    """
    Find facts whose source files no longer exist.

    Issue #620: Refactored using Extract Method pattern.
    Issue #744: Requires admin authentication.

    Returns:
        List of orphaned facts with file_path metadata
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    logger.info("Scanning for orphaned facts...")

    total_checked, orphaned_facts = await asyncio.to_thread(_scan_redis_for_orphans, kb.redis_client)
    paths = [orphan["file_path"] for orphan in orphaned_facts]
    if await asyncio.to_thread(base_unreadable, PATH.PROJECT_ROOT, paths):
        logger.warning("Orphan scan stopped: the documentation base cannot be read")
        return _stopped_orphan_response()

    logger.info(
        "Checked %d facts with file paths, found %d orphans",
        total_checked,
        len(orphaned_facts),
    )

    return _build_orphan_response(total_checked, orphaned_facts)


@router.delete("/orphans", response_model=OrphanCleanupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_orphaned_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def cleanup_orphaned_facts(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    dry_run: bool = True,
    confirm_count: int | None = None,
    confirm_digest: str | None = None,
):
    """
    Remove documentation entries whose files no longer exist.

    Issue #744: Requires admin authentication.

    Args:
        dry_run: If True, only report orphans without deleting (default: True)
        confirm_count: The number of entries to delete, as the call without it answered.
        confirm_digest: The digest that call answered with the number. Nothing is deleted until both name the
            entries as they are now.

    Returns:
        Report of orphans found and removed
    """
    found = await find_orphaned_facts(admin_check=admin_check, req=req)
    if found["status"] == "stopped":
        return {"status": "stopped", "reason": found["reason"], "dry_run": dry_run, "deleted_count": 0}
    orphaned_facts = found["orphaned_facts"]
    ids = [f["fact_key"].removeprefix("fact:") for f in orphaned_facts]
    digest = set_digest(ids)
    confirmed = not dry_run and (confirm_count, confirm_digest) == (len(ids), digest)
    removal = CleanupTally(0, [], [])
    if confirmed and ids:
        kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
        removal = await delete_facts_still_judged(
            kb, ids, lambda _fact_id, raw: file_is_gone(parsed_metadata(raw), PATH.PROJECT_ROOT)
        )

    return {
        "status": "success",
        "dry_run": dry_run,
        "orphaned_count": len(orphaned_facts),
        "deleted_count": removal.deleted,
        "incomplete": removal.incomplete,
        "not_deleted": removal.not_deleted,
        "awaiting_confirmation": 0 if confirmed else len(ids),
        "awaiting_digest": digest if ids and not confirmed else None,
        "orphaned_facts": orphaned_facts,
    }


# ===== SESSION-ORPHAN MANAGEMENT (Issue #547) =====


def _parse_fact_metadata(fact_data: dict, fact_key) -> dict | None:
    """Parse metadata from fact data, handling bytes/str and JSON parsing."""
    metadata_str = fact_data.get(b"metadata") or fact_data.get("metadata")
    if not metadata_str:
        return None

    return parse_fact_metadata(decode_redis_value(fact_key), metadata_str, strict=True)  # #18220


def _build_orphan_fact_info(key, fact_data: dict, metadata: dict, source_session_id: str) -> dict:
    """Build orphan fact information dictionary."""
    fact_key = decode_redis_value(key)
    fact_id = fact_key.replace("fact:", "")

    content = fact_data.get(b"content") or fact_data.get("content", b"")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")

    return {
        "fact_id": fact_id,
        "fact_key": fact_key,
        "session_id": source_session_id,
        "content_preview": content[:200] + ("..." if len(content) > 200 else ""),
        "category": metadata.get("category", CategoryDefaults.UNKNOWN),
        "created_at": metadata.get("created_at"),
        "important": metadata.get("important", False),
        "preserve": metadata.get("preserve", False),
    }


def _scan_redis_for_session_orphans(redis_client, existing_session_ids: set) -> tuple:
    """
    Scan Redis for session-orphan facts.

    Args:
        redis_client: Redis client for scanning
        existing_session_ids: Set of valid session IDs

    Returns:
        Tuple of (total_checked, total_with_session, orphaned_facts, session_stats)
    """
    orphaned_facts = []
    session_stats = {}  # session_id -> count
    cursor = 0
    total_checked = 0
    total_with_session = 0

    while True:
        cursor, keys = scan_fact_keys(redis_client, cursor, 100)
        if not keys:
            if cursor == 0:
                break
            continue

        # Use pipeline for batch metadata fetch
        pipe = redis_client.pipeline()
        for key in keys:
            pipe.hgetall(key)
        results = pipe.execute()

        for key, fact_data in zip(keys, results):
            if not fact_data:
                continue

            total_checked += 1
            metadata = _parse_fact_metadata(fact_data, key)
            if not metadata:
                continue

            source_session_id = metadata.get("source_session_id")
            if not source_session_id or is_kept(metadata):
                continue

            total_with_session += 1

            # Check if this session still exists
            if source_session_id not in existing_session_ids:
                orphaned_facts.append(_build_orphan_fact_info(key, fact_data, metadata, source_session_id))
                session_stats[source_session_id] = session_stats.get(source_session_id, 0) + 1

        if cursor == 0:
            break

    return total_checked, total_with_session, orphaned_facts, session_stats


async def _existing_session_ids(chat_manager) -> set:
    """The ids of the chats there are, which may be none. Raises 503 when the chats folder cannot be read.

    The folder is read before the listing, which creates a missing one and answers ``[]`` when it fails.
    """
    try:
        await asyncio.to_thread(os.listdir, chat_manager._get_chats_directory())
    except OSError:
        detail = "The chat folder cannot be read, so no entry was judged or removed."
        raise HTTPException(status_code=503, detail=detail) from None
    return {s["id"] for s in await chat_manager.list_sessions_fast()}


def _named_on_disk(folder: str, session_ids) -> set:
    """Those of *session_ids* a file in the chats folder still names: the listing leaves out a chat it cannot read."""
    names = os.listdir(folder)
    return {sid for sid in session_ids if any(str(sid) in name for name in names)}


@router.get("/session-orphans", response_model=FindSessionOrphansResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="find_session_orphan_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def find_session_orphan_facts(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
):
    """
    Find facts from deleted chat sessions (session-orphans).

    Issue #547: Detects facts that have source_session_id metadata pointing
    to sessions that no longer exist. These are orphaned data from deleted
    conversations.
    Issue #744: Requires admin authentication.

    Returns:
        List of facts with their session_id and fact details
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    from utils.chat_utils import get_chat_history_manager

    chat_manager = get_chat_history_manager(req)
    if chat_manager is None:
        raise HTTPException(status_code=500, detail="Chat history manager not available")

    existing_session_ids = await _existing_session_ids(chat_manager)

    logger.info(
        "Scanning for session-orphan facts (existing sessions: %d)",
        len(existing_session_ids),
    )

    (
        total_checked,
        total_with_session,
        orphaned_facts,
        session_stats,
    ) = await asyncio.to_thread(_scan_redis_for_session_orphans, kb.redis_client, existing_session_ids)
    named = await asyncio.to_thread(_named_on_disk, chat_manager._get_chats_directory(), session_stats)
    orphaned_facts = [fact for fact in orphaned_facts if fact["session_id"] not in named]
    session_stats = {sid: count for sid, count in session_stats.items() if sid not in named}

    logger.info(
        "Session-orphan scan: checked %d facts, %d with session tracking, %d orphans found",
        total_checked,
        total_with_session,
        len(orphaned_facts),
    )

    return {
        "status": "success",
        "total_facts_checked": total_checked,
        "facts_with_session_tracking": total_with_session,
        "orphaned_count": len(orphaned_facts),
        "orphaned_sessions": len(session_stats),
        "session_breakdown": session_stats,
        "orphaned_facts": orphaned_facts[:50],
    }


def _session_orphan_rule(session_by_id: dict, preserve_important: bool):
    """Whether a session's entry may still go, judged on its metadata as it stands at the delete."""

    def _judged(fact_id: str, raw: str) -> bool:
        metadata = parsed_metadata(raw)
        if metadata is None or is_kept(metadata):
            return False
        if preserve_important and (metadata.get("important") or metadata.get("preserve")):
            return False
        return metadata.get("source_session_id") == session_by_id[fact_id]

    return _judged


async def _delete_orphan_facts(kb, orphaned_facts: list, preserve_important: bool) -> tuple:
    """
    Delete orphan facts with optional preservation (Issue #665: extracted helper).

    Returns:
        Tuple of (deleted_count, preserved_count, preserved_facts_list)
    """
    preserved_facts = []
    session_by_id = {}

    for fact in orphaned_facts:
        if preserve_important and (fact.get("important") or fact.get("preserve")):
            preserved_facts.append({"fact_id": fact["fact_id"], "reason": "marked as important/preserve"})
            continue
        session_by_id[fact["fact_id"]] = fact["session_id"]

    removal = await delete_facts_still_judged(
        kb, list(session_by_id), _session_orphan_rule(session_by_id, preserve_important)
    )
    if removal.not_deleted or removal.incomplete:
        logger.warning(
            "Session-orphan cleanup: not deleted %s, deleted incompletely %s",
            removal.not_deleted,
            removal.incomplete,
        )

    return removal.deleted, len(preserved_facts), preserved_facts


@router.delete("/session-orphans", response_model=CleanupSessionOrphansResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_session_orphan_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def cleanup_session_orphan_facts(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    dry_run: bool = Query(True, description="If True, only report without deleting"),
    preserve_important: bool = Query(True, description="Keep facts marked as important"),
):
    """
    Remove facts from deleted chat sessions.

    Issue #547: Cleans up orphaned KB data from deleted conversations.
    Issue #665: Refactored to use extracted helper.
    Issue #744: Requires admin authentication.

    Args:
        dry_run: If True, only report orphans without deleting (default: True)
        preserve_important: If True, keep facts marked as important/preserve (default: True)
    """
    orphans_response = await find_session_orphan_facts(req)
    orphaned_facts = orphans_response.get("orphaned_facts", [])

    if not orphaned_facts:
        return {
            "status": "success",
            "message": "No session-orphaned facts found",
            "deleted_count": 0,
            "preserved_count": 0,
        }

    deleted_count = 0
    preserved_count = 0
    preserved_facts = []

    if not dry_run:
        logger.info(
            "Cleaning up %d session-orphan facts (preserve_important=%s)",
            len(orphaned_facts),
            preserve_important,
        )
        kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
        deleted_count, preserved_count, preserved_facts = await _delete_orphan_facts(
            kb, orphaned_facts, preserve_important
        )
        logger.info(
            "Session-orphan cleanup: deleted=%d, preserved=%d",
            deleted_count,
            preserved_count,
        )

    return {
        "status": "success",
        "dry_run": dry_run,
        "orphaned_count": orphans_response.get("orphaned_count", 0),
        "deleted_count": deleted_count,
        "preserved_count": preserved_count,
        "preserved_facts": preserved_facts[:20] if preserved_facts else None,
        "session_breakdown": orphans_response.get("session_breakdown", {}),
    }


# ===== IMPORT/EXPORT OPERATIONS =====


@router.post("/import/scan", response_model=ScanUnimportedFilesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="scan_for_unimported_files",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def scan_for_unimported_files(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    directory: str = "docs",
):
    """Scan directory for files that need to be imported

    Issue #744: Requires admin authentication.
    """
    from models.knowledge_import_tracking import ImportTracker

    tracker = ImportTracker()
    # Use project-relative path instead of absolute path
    base_path = PathLib(__file__).parent.parent.parent
    scan_path = base_path / directory

    # Issue #358 - avoid blocking
    if not await asyncio.to_thread(scan_path.exists):
        raise HTTPException(status_code=404, detail=f"Directory not found: {directory}")

    unimported = []
    needs_reimport = []

    # Scan for markdown files
    # Issue #358 - avoid blocking with lambda for proper rglob() execution in thread
    md_files = await asyncio.to_thread(lambda: list(scan_path.rglob("*.md")))
    for file_path in md_files:
        if tracker.needs_reimport(str(file_path)):
            if tracker.is_imported(str(file_path)):
                needs_reimport.append(str(file_path.relative_to(base_path)))
            else:
                unimported.append(str(file_path.relative_to(base_path)))

    return {
        "status": "success",
        "directory": directory,
        "unimported_files": unimported,
        "needs_reimport": needs_reimport,
        "total_unimported": len(unimported),
        "total_needs_reimport": len(needs_reimport),
    }


@router.post("/export", response_model=ExportKnowledgeResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="export_knowledge",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def export_knowledge(
    admin_check: bool = Depends(check_admin_permission),
    request: ExportRequest = None,
    req: Request = None,
):
    """
    Export knowledge base facts to JSON, CSV, or Markdown.

    Issue #79: Bulk Operations - Export functionality
    Issue #744: Requires admin authentication.

    Request body:
    - format: "json", "csv", or "markdown" (default: "json")
    - filters: Optional filters (categories, tags, date_from, date_to, fact_ids)
    - include_metadata: Include metadata in export (default: True)
    - include_tags: Include tags in export (default: True)
    - include_embeddings: Include vector embeddings (default: False, large file)

    Returns:
    - success: Boolean status
    - format: Export format used
    - total_facts: Number of facts exported
    - data: Export data as string
    - exported_at: ISO timestamp
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    # Extract filters
    filters = request.filters
    categories = filters.categories if filters else None
    tags = filters.tags if filters else None
    fact_ids = filters.fact_ids if filters else None
    date_from = filters.date_from if filters else None
    date_to = filters.date_to if filters else None

    logger.info(f"Export request: format={request.format.value}, include_metadata={request.include_metadata}")

    return await kb.export_facts(
        audit_actor=await request_actor(req),
        format=request.format.value,
        categories=categories,
        tags=tags,
        fact_ids=fact_ids,
        date_from=date_from,
        date_to=date_to,
        include_metadata=request.include_metadata,
        include_tags=request.include_tags,
        include_embeddings=request.include_embeddings,
    )


@router.post("/import", response_model=ImportKnowledgeResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="import_knowledge",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def import_knowledge(
    admin_check: bool = Depends(check_admin_permission),
    request: ImportRequest = None,
    req: Request = None,
    data: str = Query(..., description="Import data string"),
):
    """
    Import facts into the knowledge base from JSON or CSV.

    Issue #79: Bulk Operations - Import functionality
    Issue #744: Requires admin authentication.

    Query parameters:
    - data: The import data as a string

    Request body:
    - format: "json" or "csv" (default: "json")
    - validate_only: Only validate without importing (default: False)
    - skip_duplicates: Skip existing facts (default: True)
    - overwrite_existing: Overwrite existing facts (default: False)
    - default_category: Default category for imported facts (default: "imported")

    Returns:
    - success: Boolean status
    - total_facts, imported, skipped, overwritten: Numbers of facts
    - errors: Any import errors; a fact naming an organization or new team the caller may not name is one (#24137)
    - validation_errors: Any validation errors
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(f"Import request: format={request.format.value}, validate_only={request.validate_only}")

    with organization_checked_writes(get_auth_middleware().get_user_from_request(req)):
        return await kb.import_facts(
            data=data,
            format=request.format.value,
            validate_only=request.validate_only,
            skip_duplicates=request.skip_duplicates,
            overwrite_existing=request.overwrite_existing,
            default_category=request.default_category,
        )


# ===== FACT MANAGEMENT ENDPOINTS =====


def _validate_update_fact_request(fact_id: str, request: UpdateFactRequest) -> None:
    """
    Validate update fact request parameters. Issue #620.

    Args:
        fact_id: The fact ID to validate
        request: The update request to validate

    Raises:
        HTTPException: If validation fails
    """
    if not fact_id or not isinstance(fact_id, str):
        raise HTTPException(status_code=400, detail="Invalid fact_id format")

    if request.content is None and request.metadata is None and not request.category:
        raise HTTPException(status_code=400, detail="At least one of content, category or metadata must be provided")


def _metadata_update(request: UpdateFactRequest) -> dict | None:
    """The metadata keys *request* changes, its top-level ``category`` included; None when it changes none."""
    if not request.category:
        return request.metadata
    return {**(request.metadata or {}), "category": request.category}


async def _get_kb_with_method(req: Request, method_name: str) -> object:
    """
    Get knowledge base instance and verify it has the required method. Issue #620.

    Args:
        req: FastAPI request object
        method_name: Name of method that must exist on kb

    Returns:
        Knowledge base instance

    Raises:
        HTTPException: If kb not initialized or method not available
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized - please check logs for errors",
        )

    if not hasattr(kb, method_name):
        op_name = method_name.replace("_", " ").title()
        raise HTTPException(
            status_code=501,
            detail=f"{op_name} operation not supported by current KB implementation",
        )

    return kb


def _handle_update_fact_result(result: dict, fact_id: str) -> dict:
    """The answer to a ``kb.update_fact`` *result*, which says ``status``; raises when the update failed (#620)."""
    if result.get("status") == "success":
        return {
            "status": "success",
            "fact_id": fact_id,
            "updated_fields": result.get("updated_fields", []),
            "vector_updated": result.get("vector_updated", False),
            "message": result.get("message", "Fact updated successfully"),
        }

    message = result.get("message", "Unknown error")
    raise_if_fact_refused(result)
    raise_fact_error(message, 400 if message == RESERVED_CATEGORY else 500)


@router.put("/fact/{fact_id}", response_model=UpdateFactResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_fact",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def update_fact(
    admin_check: bool = Depends(check_admin_permission),
    fact_id: str = Path(..., description="Fact ID to update"),
    request: UpdateFactRequest = ...,
    req: Request = None,
):
    """
    Update an existing knowledge base fact (admin only, #744).

    Parameters:
    - fact_id: UUID of the fact to update
    - content (optional): New text content
    - category (optional): New category
    - metadata (optional): merged into the stored metadata, a key left out stays; every team named is checked

    Returns:
    - status and message: success or error
    - fact_id: ID of the updated fact
    - updated_fields: List of fields that were updated
    """
    _validate_update_fact_request(fact_id, request)

    kb = await _get_kb_with_method(req, "update_fact")

    content_status = "provided" if request.content else "unchanged"
    metadata = _metadata_update(request)
    metadata_status = "provided" if metadata else "unchanged"
    if (metadata or {}).keys() & {"organization_id", "group_ids"}:  # #24050, #24137
        await require_writable_ownership(get_auth_middleware().get_user_from_request(req), metadata)
    logger.info(f"Updating fact {fact_id}: content={content_status}, metadata={metadata_status}")

    result = await kb.update_fact(fact_id=fact_id, content=request.content, metadata=metadata)

    return _handle_update_fact_result(result, fact_id)


@router.delete("/fact/{fact_id}", response_model=DeleteFactResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_fact",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def delete_fact(
    admin_check: bool = Depends(check_admin_permission),
    fact_id: str = Path(..., description="Fact ID to delete"),
    req: Request = None,
):
    """
    Delete a knowledge base fact and its vectorization.

    Issue #744: Requires admin authentication.

    Parameters:
    - fact_id: UUID of the fact to delete

    Returns:
    - status: success or error
    - fact_id: ID of the deleted fact
    - message: Success or error message
    """
    # Validate fact_id format
    if not fact_id or not isinstance(fact_id, str):
        raise HTTPException(status_code=400, detail="Invalid fact_id format")

    # Get knowledge base instance
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized - please check logs for errors",
        )

    # Check if delete_fact method exists (KnowledgeBaseV2)
    if not hasattr(kb, "delete_fact"):
        raise HTTPException(
            status_code=501,
            detail="Delete operation not supported by current knowledge base implementation",
        )

    logger.info("Deleting fact %s", fact_id)

    result = await kb.delete_fact(fact_id=fact_id)
    raise_if_fact_refused(result)  # another change holds the entry: 409, nothing deleted
    if result.get("status") == "success":  # delete_fact reports ``status``, never ``success`` (#21261)
        return {
            "status": "success",
            "fact_id": fact_id,
            "vector_deleted": True,  # delete_fact fails closed when the vector delete fails
            "message": result.get("message", "Fact deleted successfully"),
        }
    else:
        # Deletion failed - return error
        error_message = result.get("message", "Unknown error")
        if error_message == FACT_NOT_FOUND:
            raise HTTPException(status_code=404, detail=error_message)
        else:
            raise HTTPException(status_code=500, detail=error_message)


# ===== BULK OPERATION ENDPOINTS =====


@router.delete("/bulk", response_model=BulkDeleteResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="bulk_delete_facts",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def bulk_delete_facts(
    admin_check: bool = Depends(check_admin_permission),
    request: BulkDeleteRequest = None,
    req: Request = None,
):
    """
    Delete multiple facts at once.

    Issue #79: Bulk Operations - Bulk delete
    Issue #744: Requires admin authentication.

    Request body:
    - fact_ids: List of fact IDs to delete (max 500)
    - confirm: Must be True to actually delete (default: False)

    Returns:
    - success: Boolean status
    - deleted: Number of facts deleted
    - not_found: Number of facts not found
    - errors: Any deletion errors
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(
        "Bulk delete request: %s facts, confirm=%s",
        len(request.fact_ids),
        request.confirm,
    )

    if not request.confirm:
        raise HTTPException(status_code=400, detail="Set confirm to true to delete")
    result = await kb.bulk_delete(fact_ids=request.fact_ids)
    failed = result.pop("errors", 0)  # a count; the response names errors as a list
    return {**result, "errors": ["%d facts were not deleted" % failed] if failed else []}


@router.post("/bulk/category", response_model=BulkCategoryUpdateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="bulk_update_category",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def bulk_update_category(
    admin_check: bool = Depends(check_admin_permission),
    request: BulkCategoryUpdateRequest = None,
    req: Request = None,
):
    """
    Update category for multiple facts at once.

    Issue #79: Bulk Operations - Bulk category update
    Issue #744: Requires admin authentication.

    Request body:
    - fact_ids: List of fact IDs to update (max 500)
    - new_category: New category to assign

    Returns:
    - success: Boolean status
    - updated: Number of facts updated
    - errors: The ids of the facts that could not be updated
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(f"Bulk category update: {len(request.fact_ids)} facts → {request.new_category}")

    result = await kb.bulk_update_category(
        fact_ids=request.fact_ids,
        new_category=request.new_category,
    )

    return result


@router.post("/cleanup", response_model=CleanupKnowledgeBaseResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_knowledge_base",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def cleanup_knowledge_base(
    admin_check: bool = Depends(check_admin_permission),
    request: CleanupRequest = None,
    req: Request = None,
):
    """
    Clean up the knowledge base.

    Issue #79: Bulk Operations - Cleanup
    Issue #744: Requires admin authentication.

    Request body:
    - remove_empty: Remove facts with empty content (default: True)
    - remove_orphaned_tags: Remove tags with no facts (default: True)
    - fix_metadata: Restore unreadable metadata from the stored row (default: True)
    - dry_run: Only report issues without fixing (default: True)

    Returns:
    - success: Boolean status
    - dry_run: Whether this was a dry run
    - issues_found: Count of issues by type
    - issues_details: Details of issues (only in dry_run mode)
    - fixes_applied: Count of fixes applied (only when not dry_run)
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(
        f"Cleanup request: dry_run={request.dry_run}, "
        f"remove_empty={request.remove_empty}, remove_orphaned_tags={request.remove_orphaned_tags}"
    )

    result = await kb.cleanup(
        remove_empty=request.remove_empty,
        remove_orphaned_tags=request.remove_orphaned_tags,
        fix_metadata=request.fix_metadata,
        dry_run=request.dry_run,
    )

    return result


# ===== BACKUP AND RESTORE ENDPOINTS (Issue #419) =====


@router.post("/backup", response_model=CreateBackupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_backup",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def create_backup(
    admin_check: bool = Depends(check_admin_permission),
    request: BackupRequest = None,
    req: Request = None,
):
    """
    Create a backup of the knowledge base.

    Issue #419: Backup and restore functionality.
    Issue #744: Requires admin authentication.

    Request body:
    - include_embeddings: Include vector embeddings (default: True, larger file)
    - include_metadata: Include backup metadata (default: True)
    - compression: Use gzip compression (default: True)
    - description: Optional description for the backup

    Returns:
    - status: success or error
    - backup_file: Path to created backup file
    - backup_name: Name of the backup
    - facts_count: Number of facts in backup
    - file_size: Size of backup file in bytes
    - created_at: ISO timestamp of backup creation
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(f"Backup request: embeddings={request.include_embeddings}, " f"compression={request.compression}")

    return await kb.create_backup(
        audit_actor=await request_actor(req),
        include_embeddings=request.include_embeddings,
        include_metadata=request.include_metadata,
        compression=request.compression,
        description=request.description,
    )


@router.post("/restore", response_model=RestoreBackupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="restore_backup",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def restore_backup(
    admin_check: bool = Depends(check_admin_permission),
    request: RestoreRequest = None,
    req: Request = None,
):
    """
    Restore knowledge base from a backup file.

    Issue #419: Backup and restore functionality.
    Issue #744: Requires admin authentication.

    Request body:
    - backup_file: The backup's filename, from the backups list (required)
    - overwrite_existing: Overwrite existing facts (default: False)
    - skip_duplicates: Skip duplicate facts (default: True)
    - restore_embeddings: Restore vector embeddings (default: True)
    - dry_run: Only validate, don't restore (default: True)

    Returns:
    - status: success or error
    - mode: "dry_run" or "restore"
    - backup_version: Version of backup format
    - backup_created_at: When the backup was created
    - total_facts_in_backup: Number of facts in backup
    - restored: Number of facts restored (if not dry_run)
    - skipped: Number of facts skipped (if not dry_run)
    - updated: Number of facts updated (if not dry_run)
    - errors: Number of errors (if not dry_run)
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info(
        f"Restore request: file={request.backup_file}, "
        f"dry_run={request.dry_run}, overwrite={request.overwrite_existing}"
    )

    result = await kb.restore_backup(
        backup_file=request.backup_file,
        overwrite_existing=request.overwrite_existing,
        skip_duplicates=request.skip_duplicates,
        restore_embeddings=request.restore_embeddings,
        dry_run=request.dry_run,
        audit_actor=await (request_actor if request.dry_run else request_person)(req),
    )

    return result


@router.get("/backups", response_model=ListBackupsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_backups",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def list_backups(
    admin_check: bool = Depends(check_admin_permission),
    req: Request = None,
    limit: int = Query(
        default=QueryDefaults.DEFAULT_PAGE_SIZE,
        ge=1,
        le=200,
        description="Max backups to return",
    ),
):
    """
    List available knowledge base backups.

    Issue #419: Backup and restore functionality.
    Issue #744: Requires admin authentication.

    Query parameters:
    - limit: Maximum number of backups to return (default: 50, max: 200)

    Returns:
    - status: success or error
    - backup_dir: Directory containing backups
    - backups: List of backup files with metadata
    - total_count: Total number of backups found
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info("List backups request: limit=%s", limit)

    result = await kb.list_backups(limit=limit)

    return result


@router.delete("/backup", response_model=DeleteBackupResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_backup",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def delete_backup(
    admin_check: bool = Depends(check_admin_permission),
    request: DeleteBackupRequest = None,
    req: Request = None,
):
    """
    Delete a knowledge base backup file.

    Issue #419: Backup and restore functionality.
    Issue #744: Requires admin authentication.

    Request body:
    - backup_file: The filename of the backup to delete, from the backups list (required)

    Returns:
    - status: success or error
    - deleted_file: Filename of the deleted backup file
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(
            status_code=500,
            detail="Knowledge base not initialized",
        )

    logger.info("Delete backup request: file=%s", request.backup_file)
    result = await kb.delete_backup(backup_file=request.backup_file, audit_actor=await request_person(req))

    return result


# ===== KNOWLEDGE LINT ENDPOINTS =====

_provenance_log = SynthesisProvenanceLog()


async def _run_lint_scan(job_id: str, chunks: list[dict]) -> None:
    """Background task: run contradiction scan and store result in Redis."""
    logger.info("Lint job %s started (%d chunks)", job_id, len(chunks))
    try:
        detector = ContradictionDetector()
        report = await detector.scan(chunks)
        await store_report(report)
        logger.info(
            "Lint job %s finished: %d contradiction(s), %d gap(s)",
            job_id,
            len(report.contradictions),
            len(report.gaps),
        )
    except Exception:
        logger.exception("Lint job %s failed", job_id)


@router.post("/lint", response_model=StartLintResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_lint",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def start_lint(
    background_tasks: BackgroundTasks,
    req: Request,
    admin_check: bool = Depends(check_admin_permission),
):
    """Trigger a background contradiction scan of the knowledge base (Issue #4566).

    Returns immediately with a job_id; poll GET /knowledge/lint/report for results.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    job_id = generate_job_id()
    chunks = await _fetch_all_chunks(kb)
    # #19163: one audit entry per run (who, count, ids) for the quarantined chunks the lint read.
    await audit_admin_quarantine_read(req, "knowledge.lint", [str(c["id"]) for c in chunks if c.get("quarantined")])
    background_tasks.add_task(_run_lint_scan, job_id, chunks)
    logger.info("Lint job %s queued (%d chunks)", job_id, len(chunks))
    return {"status": "started", "job_id": job_id}


@router.get("/lint/report", response_model=GetLintReportResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_lint_report",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def get_lint_report(
    admin_check: bool = Depends(check_admin_permission),
):
    """Return the latest stored contradiction report from Redis (Issue #4566).

    Returns 404 if no report has been generated yet.
    """
    report = await load_report()
    if report is None:
        raise HTTPException(status_code=404, detail="No lint report available yet")
    return report


@router.get("/synthesis/log", response_model=SynthesisLogResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_synthesis_log",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def get_synthesis_log(
    limit: int = Query(
        default=50,
        ge=1,
        le=200,
        description="Max log entries to return (newest first)",
    ),
    admin_check: bool = Depends(check_admin_permission),
):
    """Return recent synthesis provenance log entries from Redis stream.

    Issue #4567: Synthesis provenance log.

    Query parameters:
    - limit: Maximum entries to return (default: 50, max: 200)

    Returns list of provenance entries with: run_id, source_docs, synthesis_ids,
    llm_model, prompt_template, ran_at, duration_ms.
    """
    entries = await _provenance_log.get_recent(limit=limit)
    return {"entries": entries, "count": len(entries)}
