# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pending (not yet applied) restore rows of the Redis-backed version store (#20711)."""

import json

import pytest

from services.workflow_versioning import VersionStoreUnavailable, WorkflowVersionStore
from tests.fixtures import make_async_redis, patch_async_redis


def _encode(record: dict) -> str:
    return json.dumps(record, ensure_ascii=False)


# ---------------------------------------------------------------------------
# pending rows: a restore that is not applied yet (#20711)
# ---------------------------------------------------------------------------


def _pending_record(version: int = 1, pending: bool = True) -> str:
    raw = {"workflow_id": "wf-1", "version": version, "data": {}, "created_at": "t", "notes": "restored from version 1"}
    return _encode({**raw, "pending": True} if pending else raw)


class TestPendingRows:
    @pytest.mark.asyncio
    async def test_a_pending_row_is_hidden_from_list_and_get(self) -> None:
        mock_redis = make_async_redis()
        mock_redis.zrevrange.return_value = ["1"]
        mock_redis.get.return_value = _pending_record()
        with patch_async_redis("services.workflow_versioning.get_async_redis_client", redis=mock_redis):
            assert await WorkflowVersionStore().list_versions("wf-1") == []
            assert await WorkflowVersionStore().get_version("wf-1", 1) is None

    @pytest.mark.asyncio
    async def test_publish_version_makes_the_row_visible(self) -> None:
        mock_redis = make_async_redis()
        mock_redis.zrevrange.return_value = ["1"]
        mock_redis.get.return_value = _pending_record()
        with patch_async_redis("services.workflow_versioning.get_async_redis_client", redis=mock_redis):
            await WorkflowVersionStore().publish_version("wf-1", 1)
            mock_redis.get.return_value = mock_redis.set.call_args.args[1]
            assert [v["version"] for v in await WorkflowVersionStore().list_versions("wf-1")] == [1]
            assert (await WorkflowVersionStore().get_version("wf-1", 1)).pending is False

    @pytest.mark.asyncio
    async def test_publish_version_of_a_missing_key_is_an_unavailable_store(self) -> None:
        mock_redis = make_async_redis()
        mock_redis.get.return_value = None
        with patch_async_redis("services.workflow_versioning.get_async_redis_client", redis=mock_redis):
            with pytest.raises(VersionStoreUnavailable):
                await WorkflowVersionStore().publish_version("wf-1", 1)
