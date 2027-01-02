# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A missing fact is told from every other result by equality to FACT_NOT_FOUND, never by substring (#22577)."""

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge_ownership as ownership_api
from api import knowledge_verification
from api.knowledge_collaboration import _write_fact_metadata
from api.knowledge_error_mapping import (
    raise_assign_error,
    raise_category_kb_error,
    raise_delete_category_error,
    raise_fact_error,
    raise_named_resource_error,
)
from api.knowledge_maintenance import _handle_update_fact_result
from api.schemas_knowledge import VerificationRequest
from knowledge.categories import CategoriesMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

#: Contains "not found" but is not the fact constant: a substring rule would turn it into a 404.
_LOOKALIKE = "Upstream index not found, retry later"


def _raised(call, *args) -> HTTPException:
    with pytest.raises(HTTPException) as err:
        call(*args)
    return err.value


@pytest.mark.parametrize("raiser", [raise_fact_error, raise_assign_error])
def test_a_missing_fact_is_a_404_whose_detail_is_the_constant(raiser):
    err = _raised(raiser, FACT_NOT_FOUND)
    assert (err.status_code, err.detail) == (404, FACT_NOT_FOUND)


def test_a_fact_path_message_that_merely_says_not_found_is_not_a_404():
    err = _raised(raise_fact_error, _LOOKALIKE)
    assert (err.status_code, err.detail) == (500, _LOOKALIKE)
    assert _raised(raise_fact_error, _LOOKALIKE, 400).status_code == 400


def test_the_substring_rule_serves_only_the_non_fact_producers():
    assert _raised(raise_named_resource_error, "Tag 'x' not found").status_code == 404
    assert _raised(raise_named_resource_error, "boom", 400).status_code == 400
    assert _raised(raise_delete_category_error, {"message": "Category not found: c"}).status_code == 404
    assert _raised(raise_category_kb_error, "Category not found: c").status_code == 404


def test_assigning_tells_a_missing_fact_from_a_missing_category():
    assert _raised(raise_assign_error, FACT_NOT_FOUND).detail == FACT_NOT_FOUND
    assert _raised(raise_assign_error, "Category not found: c").status_code == 404
    assert _raised(raise_assign_error, "boom").status_code == 500


def test_the_maintenance_update_path_is_equality_only():
    assert _raised(_handle_update_fact_result, {"message": FACT_NOT_FOUND}, "f1").status_code == 404
    assert _raised(_handle_update_fact_result, {"message": _LOOKALIKE}, "f1").status_code == 500


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "delete_on_reject", "failing"),
    [
        ("approve_fact", False, "update_fact"),
        ("reject_fact", False, "update_fact"),
        ("reject_fact", True, "delete_fact"),
    ],
)
async def test_the_verification_paths_are_equality_only(endpoint, delete_on_reject, failing):
    handler = inspect.unwrap(getattr(knowledge_verification, endpoint))
    for message, expected in ((FACT_NOT_FOUND, 404), (_LOOKALIKE, 500)):
        kb = SimpleNamespace(**{failing: AsyncMock(return_value={"status": "error", "message": message})})
        request = SimpleNamespace(app=SimpleNamespace())
        body = VerificationRequest(delete_on_reject=delete_on_reject)
        with patch.object(knowledge_verification, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
            with pytest.raises(HTTPException) as err:
                await handler(fact_id="f1", body=body, req=request)
        assert err.value.status_code == expected


class _Redis:
    async def exists(self, key):
        return 0


class _KB(CategoriesMixin):
    def redis_ready(self):
        return True

    def redis(self):
        return _Redis()


@pytest.mark.asyncio
async def test_assigning_a_missing_fact_returns_the_constant_and_the_id_separately():
    kb = _KB()
    with patch.object(_KB, "_get_category_data", AsyncMock(return_value={"path": "tech"})):
        result = await kb.assign_fact_to_category("f-missing", "c1")
    assert result == {"success": False, "message": FACT_NOT_FOUND, "fact_id": "f-missing"}


def test_an_update_that_update_fact_reports_as_done_answers_success():
    done = {"status": "success", "fact_id": "f1", "action": "updated"}
    assert _handle_update_fact_result(done, "f1")["status"] == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [True, False])
async def test_the_permissions_write_shows_only_the_stale_search_message(stale):
    kb = AsyncMock()
    kb.update_fact.return_value = {"status": "error", "message": "fixed text", "search_stale": stale}

    with pytest.raises(HTTPException) as raised:
        await _write_fact_metadata(kb, "f1", {})

    assert (raised.value.detail == "fixed text") is stale


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [True, False])
async def test_the_visibility_route_shows_only_the_stale_search_message(stale):
    kb = AsyncMock()
    kb.update_fact.return_value = {"status": "error", "message": "fixed text", "search_stale": stale}
    fact = {"metadata": {"owner_id": "a"}}
    body = SimpleNamespace(visibility="private")

    with (
        patch.object(ownership_api, "get_or_create_knowledge_base", autospec=True, return_value=kb),
        patch.object(ownership_api, "_get_fact_with_ownership", AsyncMock(return_value=fact)),
        patch.object(ownership_api, "_get_user_from_request", autospec=True, return_value="a"),
        pytest.raises(HTTPException) as raised,
    ):
        await ownership_api.update_fact_visibility.__wrapped__("f1", body, MagicMock())

    assert (raised.value.detail == "fixed text") is stale
