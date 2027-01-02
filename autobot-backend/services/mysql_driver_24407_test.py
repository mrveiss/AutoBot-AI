# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A MySQL database with no driver installed is answered plainly (#24407)."""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.mysql_driver import MYSQL_UNAVAILABLE, load_mysql_driver
from services.nl_database_service import NLDatabaseService

URL = "mysql://reader@db.example.invalid/shop"


@pytest.mark.asyncio
async def test_querying_and_training_say_mysql_is_not_available(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "aiomysql", None)
    service = NLDatabaseService()
    service.initialize = AsyncMock()

    _rows, query_error = await service._safe_execute_query("SELECT 1", URL, "shop")
    trained = await service.train_on_external_db(URL, "shop", db_type="mysql")

    assert MYSQL_UNAVAILABLE in query_error
    assert trained == {"success": False, "error": MYSQL_UNAVAILABLE, "db_id": "shop"}


def test_an_installed_driver_is_used(monkeypatch) -> None:
    driver = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "aiomysql", driver)

    assert load_mysql_driver() is driver
