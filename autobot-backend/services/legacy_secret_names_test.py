# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-name decisions of the legacy-secret importers (#21899), with the two database steps stood in."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

from services import legacy_secret_names as names
from services.json_secrets_importer import _build_secret_grant

_ROOT = bytes(range(32))
_NAME = "zq-name"


def _sealed(value: bytes = b"v", secret_type: str = "api_key"):
    secret, grant = _build_secret_grant({"id": "l1", "name": _NAME, "type": secret_type}, value, _ROOT)
    secret.is_active = True
    return secret, grant


def _pending(value: bytes = b"v", secret_type: str = "api_key", source_id: str = "l1"):
    secret, grant = _sealed(value, secret_type)
    return names.PendingSecret(source_id, secret, grant, value)


async def _persist(monkeypatch, item, holders, insert=None, **kwargs):
    monkeypatch.setattr(names, "_holders", holders)
    monkeypatch.setattr(names, "_insert", insert or AsyncMock())
    report = names.SecretImportReport()
    await names.persist_by_name(MagicMock(), [item], root_key=_ROOT, report=report, **kwargs)
    return report


@pytest.mark.asyncio
async def test_a_lost_race_to_the_same_value_is_held_not_a_clash(monkeypatch):
    winner = _sealed()
    insert = AsyncMock(side_effect=IntegrityError("insert", {}, Exception()))
    report = await _persist(monkeypatch, _pending(), AsyncMock(side_effect=[[], [winner]]), insert)
    assert report.held_already == {"l1": str(winner[0].id)} and report.clashes == [] and report.failed == []


@pytest.mark.asyncio
async def test_a_database_error_is_reported_by_its_class_only(monkeypatch):
    broken = AsyncMock(side_effect=DBAPIError("select", {"name": _NAME}, Exception(_NAME)))
    report = await _persist(monkeypatch, _pending(), broken)
    assert report.failed == ["l1: persist failed (DBAPIError)"]


@pytest.mark.asyncio
async def test_a_holder_of_another_type_is_a_clash(monkeypatch):
    holder = _sealed(secret_type="password")
    report = await _persist(monkeypatch, _pending(), AsyncMock(return_value=[holder]))
    assert report.held_already == {} and report.clashes[0].secret_ids == (str(holder[0].id),)


@pytest.mark.asyncio
async def test_an_inactive_holder_is_a_clash(monkeypatch):
    holder = _sealed()
    holder[0].is_active = False
    report = await _persist(monkeypatch, _pending(), AsyncMock(return_value=[holder]))
    assert report.held_already == {} and report.clashed == 1


@pytest.mark.asyncio
async def test_an_unreadable_row_under_the_name_makes_it_a_clash(monkeypatch):
    item, insert = _pending(), AsyncMock()
    unreadable = [names.UnreadableRow("bad", item.secret.owner_vault, _NAME)]
    report = await _persist(monkeypatch, item, AsyncMock(return_value=[]), insert, unreadable=unreadable)
    assert report.clashes == [names.NameClash(("l1",), (), ("bad",))] and insert.await_count == 0


@pytest.mark.asyncio
async def test_a_name_that_is_not_text_is_reported_and_not_looked_up(monkeypatch):
    item, holders = _pending(), AsyncMock()
    item.secret.name = ["not", "text"]
    report = await _persist(monkeypatch, item, holders)
    assert report.failed == ["l1: name is not text"] and holders.await_count == 0
