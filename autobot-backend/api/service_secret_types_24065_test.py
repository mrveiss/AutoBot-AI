# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A kind of secret that belongs to a service is offered to no person and to no agent (#24065)."""

from __future__ import annotations

import pytest

from api.coordination_issue_claims_credential import CLAIMS_SECRET_TYPE
from autobot_shared.service_secret_types import ServiceSecretType
from autobot_shared.status_enums import SecretType
from llm_shared.provider_auth import PROVIDER_AUTH_SECRET_TYPE


def test_the_stored_values_stay_the_same() -> None:
    """Rows already written are found by these words."""
    assert (CLAIMS_SECRET_TYPE, PROVIDER_AUTH_SECRET_TYPE) == ("issue_claims_client", "provider_auth_token")
    assert {kind.value for kind in ServiceSecretType} == {CLAIMS_SECRET_TYPE, PROVIDER_AUTH_SECRET_TYPE}


@pytest.mark.parametrize("kind", list(ServiceSecretType))
def test_a_service_kind_is_offered_to_nobody(kind: ServiceSecretType) -> None:
    """``concrete`` feeds the secrets page and the API; ``expand`` answers an agent that may use "any"."""
    assert kind.value not in {member.value for member in SecretType}
    assert kind.value not in {member.value for member in SecretType.expand({SecretType.ANY})}
