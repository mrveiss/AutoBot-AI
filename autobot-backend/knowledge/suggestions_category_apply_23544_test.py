# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Auto-applying a suggested category reads the result shape ``assign_fact_to_category`` returns (#23544)."""

import pytest

from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.suggestions import SuggestionsMixin

_SUGGESTION = [{"category_path": "tech/python", "confidence": 0.9}]


class _KB(SuggestionsMixin):
    def __init__(self, assign_result):
        self._assign_result = assign_result

    async def assign_fact_to_category(self, fact_id, category_id):
        return self._assign_result


@pytest.mark.asyncio
async def test_a_successful_assignment_is_reported_applied():
    result: dict = {}
    kb = _KB({"success": True, "fact_id": "f1", "category_id": "tech/python"})
    await kb._apply_category_suggestion("f1", _SUGGESTION, 0.5, result)
    assert result["applied_category"] == "tech/python"
    assert "category_error" not in result


@pytest.mark.asyncio
async def test_a_failed_assignment_reports_its_message_not_applied():
    result: dict = {}
    kb = _KB({"success": False, "message": FACT_NOT_FOUND, "fact_id": "f1"})
    await kb._apply_category_suggestion("f1", _SUGGESTION, 0.5, result)
    assert "applied_category" not in result
    assert result["category_error"] == FACT_NOT_FOUND
