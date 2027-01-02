# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A claim store for tests: fakeredis, which runs the ``work_claims`` Lua for real.

Importing ``fact_claim_store`` into a test module applies it to every test there.
"""

import fakeredis
import fakeredis.aioredis
import pytest

from autobot_shared.coordination import work_claims


@pytest.fixture(autouse=True)
def fact_claim_store(monkeypatch):
    server = fakeredis.FakeServer()

    async def _client(database: str = "main"):
        # A client per call: a test client runs each request on its own event loop.
        return fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)

    monkeypatch.setattr(work_claims, "get_async_redis_client", _client)
