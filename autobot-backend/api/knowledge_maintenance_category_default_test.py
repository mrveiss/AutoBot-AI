# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Coverage for the ``category`` default in ``process_fact_metadata`` and
``build_orphan_fact_info`` (#14047)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.knowledge_maintenance import delete_fact
from constants.threshold_constants import CategoryDefaults
from knowledge.fact_delete import FACT_NOT_FOUND
from services.knowledge.maintenance_scans import build_orphan_fact_info, process_fact_metadata


class TestProcessFactMetadata:
    def test_missing_category_defaults_to_unknown(self):
        metadata_str = json.dumps({"fact_id": "f1"})

        info = process_fact_metadata(metadata_str, "fact:f1", "2026-01-01T00:00:00")

        assert info["category"] == CategoryDefaults.UNKNOWN

    def test_explicit_category_overrides_default(self):
        metadata_str = json.dumps({"fact_id": "f1", "category": "security"})

        info = process_fact_metadata(metadata_str, "fact:f1", "2026-01-01T00:00:00")

        assert info["category"] == "security"


class TestBuildOrphanFactInfo:
    def test_missing_category_defaults_to_unknown(self):
        info = build_orphan_fact_info("fact:f1", {"content": b"hello"}, {}, "session-1")

        assert info["category"] == CategoryDefaults.UNKNOWN

    def test_explicit_category_overrides_default(self):
        info = build_orphan_fact_info("fact:f1", {"content": b"hello"}, {"category": "security"}, "session-1")

        assert info["category"] == "security"


class TestDeleteFactRoute:
    """``DELETE /fact/{id}`` maps ``delete_fact``'s ``status`` result to HTTP codes (#21261)."""

    @staticmethod
    async def _call(delete_result):
        kb = SimpleNamespace(delete_fact=AsyncMock(return_value=delete_result))
        req = SimpleNamespace(app=SimpleNamespace())
        with patch("api.knowledge_maintenance.get_or_create_knowledge_base", AsyncMock(return_value=kb)):
            return await delete_fact(admin_check=True, fact_id="f1", req=req)

    @pytest.mark.asyncio
    async def test_success_returns_200_payload(self):
        result = await self._call({"status": "success", "message": "deleted"})

        assert result["status"] == "success"
        assert result["fact_id"] == "f1"

    @pytest.mark.asyncio
    async def test_fact_not_found_is_404(self):
        with pytest.raises(HTTPException) as exc:
            await self._call({"status": "error", "message": FACT_NOT_FOUND})

        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_other_error_is_500(self):
        with pytest.raises(HTTPException) as exc:
            await self._call({"status": "error", "message": "vector delete failed"})

        assert exc.value.status_code == 500
