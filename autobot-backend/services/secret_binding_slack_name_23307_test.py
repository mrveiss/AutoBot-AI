# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack user-token entry is selected by one exact structured rule, never a substring match.

The rule (``services.secret_binding.is_slack_user_token_name``) is applied by the account picker and by the verifier,
so a same-user secret of another connector can be neither offered nor registered as an approver identity.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import secret_binding
from services import slack_identity as identity_module
from services.credential_write import connector_secret_name

UUID = "7c0f2f0e-0000-4000-8000-000000000001"
GOOD = connector_secret_name(f"slack:{UUID}")


def test_the_exact_slack_entry_name_is_accepted():
    assert GOOD == f"connector:slack:{UUID}:auth"
    assert secret_binding.is_slack_user_token_name(GOOD) is True


@pytest.mark.parametrize(
    "name",
    [
        connector_secret_name(f"github:{UUID}"),
        connector_secret_name(f"slackbot:{UUID}"),
        connector_secret_name("slack:not-a-uuid"),
        connector_secret_name("slack"),
        connector_secret_name(f"slack:{UUID}:extra"),
        connector_secret_name(f"slack:{UUID.upper()}"),
        connector_secret_name(f"slack:{UUID.replace('-', '')}"),
        f"connector:slack:{UUID}",
        f"xconnector:slack:{UUID}:auth",
        f"connector:slack:{UUID}:auth ",
        "connector:slack:x:y",
        "slack-user-token",
        "",
        None,
        42,
    ],
)
def test_nothing_else_is_a_slack_entry(name):
    assert secret_binding.is_slack_user_token_name(name) is False


def _service(name):
    row = {"id": "sec-1", "name": name, "created_by": "owner", "updated_at": "v1"}
    return MagicMock(get_secret=MagicMock(return_value=row))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [connector_secret_name(f"github:{UUID}"), connector_secret_name(f"slackbot:{UUID}"), "connector:slack:x:y"],
)
async def test_a_same_user_secret_that_is_not_a_slack_entry_is_refused_at_registration_and_never_loaded(name):
    load = AsyncMock(side_effect=AssertionError("a non-Slack secret must never be loaded"))
    with (
        patch("services.secret_binding.get_secrets_service", return_value=_service(name)),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
    ):
        assert await identity_module.confirm_slack_identity("owner", "sec-1") is None
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_slack_entry_is_accepted_up_to_the_token_read():
    load = AsyncMock(return_value={"token": "xoxp-1"})
    with (
        patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
        patch.object(identity_module, "_auth_test", AsyncMock(return_value=identity_module.SlackIdentity("T", "U"))),
    ):
        identity = await identity_module.confirm_slack_identity("owner", "sec-1")
    assert (identity.user_id, identity.secret_version) == ("U", "v1")
    load.assert_awaited_once()
