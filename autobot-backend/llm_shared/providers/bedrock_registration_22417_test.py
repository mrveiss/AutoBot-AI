# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bedrock is registered only when a credential is found (#22417): the AWS chain is stubbed, never walked."""

from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from llm_shared.providers.bedrock_credentials import load_credentials_from_vault

#: By its full name: the conftest package stub answers ``from llm_shared.providers import bootstrap`` with a mock.
bootstrap = importlib.import_module("llm_shared.providers.bootstrap")
_VAULT_GLOBALS = load_credentials_from_vault.__globals__


@pytest.fixture(autouse=True)
def empty_vault(monkeypatch):
    vault = MagicMock()
    vault.list_secrets.return_value = []
    monkeypatch.setitem(_VAULT_GLOBALS, "get_secrets_service", lambda: vault)
    return vault


def _chain(monkeypatch, **get_credentials) -> MagicMock:
    """Stand in for the whole of boto3, which CI does not install."""
    session = MagicMock(spec=["get_credentials"])
    session.get_credentials = MagicMock(**get_credentials)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=lambda: session))
    return session


def _registered() -> list[str]:
    registry, fallback = MagicMock(), []
    bootstrap._register_bedrock(registry, fallback)
    assert registry.register.call_count == len(fallback)
    return fallback


def test_a_host_with_a_role_gets_bedrock(monkeypatch) -> None:
    _chain(monkeypatch, return_value=object())
    assert _registered() == ["bedrock"]


def test_a_chain_that_finds_nothing_registers_nothing(monkeypatch) -> None:
    session = _chain(monkeypatch, return_value=None)
    assert _registered() == []
    session.get_credentials.assert_called_once_with()


def test_a_failing_lookup_registers_nothing_and_does_not_raise(monkeypatch) -> None:
    _chain(monkeypatch, side_effect=RuntimeError("broken profile"))
    assert _registered() == []


def test_a_vault_pair_registers_without_walking_the_chain(monkeypatch, empty_vault) -> None:
    session = _chain(monkeypatch, return_value=None)
    empty_vault.list_secrets.return_value = [{"name": _VAULT_GLOBALS["BEDROCK_VAULT_ENTRY_NAME"]}]
    assert _registered() == ["bedrock"]
    session.get_credentials.assert_not_called()
    empty_vault.get_secret.assert_not_called()  # start-up reads no value and writes no access audit


def test_an_unlisted_vault_still_asks_the_chain(monkeypatch, empty_vault) -> None:
    empty_vault.list_secrets.side_effect = OSError("database is locked")
    _chain(monkeypatch, return_value=object())
    assert _registered() == ["bedrock"]


def test_without_boto3_nothing_is_registered(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "boto3", None)  # makes ``import boto3`` raise ImportError
    assert _registered() == []
