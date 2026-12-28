# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one service-account JSON parser (#23464, #23409): only a real service-account object passes."""

import json

import pytest

from services.provider_service_account import service_account_info

_INFO = {"type": "service_account", "project_id": "p", "client_email": "a@p.iam.example"}


def test_a_service_account_object_is_returned_parsed():
    assert service_account_info(json.dumps(_INFO)) == _INFO


@pytest.mark.parametrize(
    "raw",
    [None, "", "/etc/key.json", "{not json", "[1, 2]", json.dumps({"type": "authorized_user"})],
)
def test_anything_else_is_not_a_service_account(raw):
    assert service_account_info(raw) is None
