# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A missing fact is told from other not-found results by equality to FACT_NOT_FOUND (#22577)."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.knowledge_error_mapping import raise_category_kb_error, raise_delete_category_error, raise_kb_error
from knowledge.categories import CategoriesMixin
from knowledge.fact_delete import FACT_NOT_FOUND


@pytest.mark.parametrize("raiser", [raise_kb_error, raise_category_kb_error])
def test_a_missing_fact_is_a_404_whose_detail_is_the_constant(raiser):
    with pytest.raises(HTTPException) as err:
        raiser(FACT_NOT_FOUND)
    assert (err.value.status_code, err.value.detail) == (404, FACT_NOT_FOUND)


def test_the_substring_rule_still_serves_the_non_fact_not_found_messages():
    with pytest.raises(HTTPException) as err:
        raise_kb_error("Tag not found: x")
    assert (err.value.status_code, err.value.detail) == (404, "Tag not found: x")
    with pytest.raises(HTTPException) as err:
        raise_delete_category_error({"message": "Category not found: c"})
    assert err.value.status_code == 404


class _Redis:
    async def exists(self, key):
        return 0


class _KB(CategoriesMixin):
    _aioredis_client = object()

    def redis(self):
        return _Redis()


@pytest.mark.asyncio
async def test_assigning_a_missing_fact_returns_the_constant_and_the_id_separately():
    kb = _KB()
    with patch.object(_KB, "_get_category_data", AsyncMock(return_value={"path": "tech"})):
        result = await kb.assign_fact_to_category("f-missing", "c1")
    assert result == {"success": False, "message": FACT_NOT_FOUND, "fact_id": "f-missing"}
