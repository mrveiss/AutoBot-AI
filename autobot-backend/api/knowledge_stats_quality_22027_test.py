# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who sees what of the knowledge stats: everyone the two totals, administrators the rest (#22027)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api import knowledge as mod
from api import knowledge_maintenance
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.api_routing.router_routes import effective_routes

_FIGURES = {"quality_status": "ok", "quality_score": 81.5, "warnings_count": 4, "quarantined_count": 2}
_TOTALS = {"quality_status": "ok", "quality_score": 81.5, "warnings_count": 4}


async def _stats(role: str, kb: object = "kb"):
    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(mod, "fetch_kb_core_stats", AsyncMock(return_value={"status": "online", "total_facts": 12})),
        patch.object(mod, "quality_figures", AsyncMock(return_value=dict(_FIGURES))),
        patch.object(mod, "doc_index_run_status", AsyncMock(return_value=None)),
    ):
        return await mod.get_knowledge_stats(current_user={"role": role}, req=SimpleNamespace(app=None))


@pytest.mark.asyncio
async def test_a_reader_gets_the_two_totals_and_nothing_else() -> None:
    answer = await _stats("user")

    assert json.loads(answer.body) == _TOTALS


@pytest.mark.asyncio
async def test_an_administrator_gets_the_statistics_and_the_quarantined_count() -> None:
    answer = await _stats("admin")

    assert (answer.total_facts, answer.quality_score, answer.warnings_count, answer.quarantined_count) == (
        12,
        81.5,
        4,
        2,
    )


def _dependencies(router, endpoint) -> list:
    mounted = [m for m in effective_routes(router) if getattr(m.route, "endpoint", None) is endpoint]
    return [d.call for d in mounted[0].route.dependant.dependencies]


def test_the_totals_need_a_signed_in_person_and_the_list_of_problems_an_administrator() -> None:
    assert get_current_user in _dependencies(mod.router, mod.get_knowledge_stats)
    report = _dependencies(knowledge_maintenance.router, knowledge_maintenance.get_data_quality_metrics)
    assert check_admin_permission in report
