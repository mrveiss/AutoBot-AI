# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A claim store for tests: fakeredis, which runs the ``work_claims`` Lua for real.

Importing ``claim_store`` into a test module applies it to every test there.
"""

import fakeredis
import fakeredis.aioredis
import pytest

from autobot_shared.coordination import work_claims


@pytest.fixture(autouse=True)
def claim_store(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def _client(database: str = "main"):
        return client

    monkeypatch.setattr(work_claims, "get_async_redis_client", _client)
    return client
