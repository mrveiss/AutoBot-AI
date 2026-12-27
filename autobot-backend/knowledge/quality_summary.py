# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The short figures of the knowledge quality report (``GET /quality``)."""

from __future__ import annotations

from typing import Any, Dict, List

from knowledge.entry_access import private_to_nobody


def build_quality_summary(facts: List[Dict[str, Any]], issues: List[Dict[str, Any]]) -> Dict[str, Any]:
    """How many facts there are, how many have issues, and how many are private and have no owner (#24012)."""
    return {
        "total_facts": len(facts),
        "facts_with_issues": len({i.get("fact_id") for i in issues if i.get("fact_id")}),
        "critical_issues": len([i for i in issues if i.get("severity") == "critical"]),
        "warnings": len([i for i in issues if i.get("severity") == "warning"]),
        "private_without_owner": private_to_nobody(facts),
    }
