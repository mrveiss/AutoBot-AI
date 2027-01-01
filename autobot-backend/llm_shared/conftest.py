# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fixtures for every test under ``llm_shared``."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def _no_aws_lookup_outside_the_test(monkeypatch):
    """A real registry build asks the vault and the AWS chain for Bedrock (#22417): neither leaves the test.

    A test that needs a vault entry or a chain stubs its own, after this one.
    """
    from llm_shared.providers.bedrock_credentials import load_credentials_from_vault

    vault = MagicMock()
    vault.get_secret.return_value = None
    vault.list_secrets.return_value = []
    monkeypatch.setitem(load_credentials_from_vault.__globals__, "get_secrets_service", lambda: vault)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
