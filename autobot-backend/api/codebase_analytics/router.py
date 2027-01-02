# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Main router combining all codebase analytics endpoints
"""

from fastapi import APIRouter, Depends

from auth_middleware import check_admin_permission

# #24434: importing it registers the post-approval action, so the handler exists before any approve().
from . import legacy_removal  # noqa: F401

# Issue #244: Cross-Language Pattern Detector
# Issue #208: Code Pattern Detection & Optimization
from .endpoints import api_endpoints  # Issue #527: API Endpoint Checker
from .endpoints import environment  # Issue #538: Environment analysis
from .endpoints import environment_default_model  # Issue #15502: AI filter model served to the UI
from .endpoints import impact  # Issue #13506: impact analysis (REST/GUI path)
from .endpoints import last_results  # Issue #20491: the last finished result of each analysis
from .endpoints import ownership  # Issue #248: Code Ownership and Expertise Map
from .endpoints import (
    cache,
    call_graph,
    charts,
    cross_language_patterns,
    declarations,
    dependencies,
    duplicates,
    import_tree,
    indexing,
    pattern_analysis,
)
from .endpoints import queue as queue_router
from .endpoints import (
    report,
    run_state,
    sources,
    stats,
)
from .endpoints.shared import require_source_access  # Issue #12358: per-source authz

# Create main router — prefix provided by analytics_routers.py registry (#1027)
# Issue #12358: check_admin_permission gates the router; require_source_access adds
# per-source ownership so one admin cannot read another admin's PRIVATE source.
router = APIRouter(
    tags=["codebase-analytics"],
    dependencies=[Depends(check_admin_permission), Depends(require_source_access)],
)

# Include all endpoint routers
router.include_router(indexing.router)
router.include_router(stats.router)
router.include_router(run_state.router)  # Issue #21003: partial-run label
router.include_router(charts.router)
router.include_router(dependencies.router)
router.include_router(import_tree.router)
router.include_router(call_graph.router)
router.include_router(declarations.router)
router.include_router(duplicates.router)
router.include_router(cache.router)
router.include_router(report.router)
router.include_router(api_endpoints.router)  # Issue #527: API Endpoint Checker
router.include_router(environment.router)  # Issue #538: Environment analysis
router.include_router(environment_default_model.router)  # Issue #15502
router.include_router(cross_language_patterns.router)  # Issue #244: Cross-Language Patterns
router.include_router(pattern_analysis.router)  # Issue #208: Code Pattern Detection
router.include_router(ownership.router)  # Issue #248: Code Ownership and Expertise Map
router.include_router(sources.router)  # Issue #1133: Code Source Registry
router.include_router(queue_router.router)  # Issue #1133: Index job queue
router.include_router(impact.router)  # Issue #13506: what transitively calls a node
router.include_router(last_results.router)  # Issue #20491
