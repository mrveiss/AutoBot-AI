# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""IntegrationConfig makes no security claim its code does not implement (#13643)."""

import pytest

from integrations.base import IntegrationConfig

_CREDENTIAL_FIELDS = ("api_key", "api_secret", "token", "password")


@pytest.mark.parametrize("field", _CREDENTIAL_FIELDS)
def test_credential_field_does_not_claim_encryption(field: str) -> None:
    description = IntegrationConfig.model_fields[field].description or ""
    assert "encrypt" not in description.lower()
    assert "plaintext" in description.lower()


def test_openapi_schema_carries_no_encryption_claim() -> None:
    properties = IntegrationConfig.model_json_schema()["properties"]
    for field in _CREDENTIAL_FIELDS:
        assert "encrypt" not in properties[field]["description"].lower()
