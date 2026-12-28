# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack user-token entry is selected by one exact structured rule, never a substring match.

The rule (``services.secret_binding.is_slack_user_token_name``) is applied by the account picker and by the verifier,
so a same-user secret of another connector can be neither offered nor registered as an approver identity.
"""

import contextlib
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import credential_read, secret_binding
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
        patch("services.secret_binding.served_vault_stamp", AsyncMock(return_value="")),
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
        patch("services.secret_binding.served_vault_stamp", AsyncMock(return_value="")),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
        patch.object(identity_module, "_auth_test", AsyncMock(return_value=identity_module.SlackIdentity("T", "U"))),
    ):
        identity = await identity_module.confirm_slack_identity("owner", "sec-1")
    assert (identity.user_id, identity.secret_version) == ("U", "v1|")
    load.assert_awaited_once()


OWNER = "owner"


@contextlib.contextmanager
def _stamp(value):
    """The vault-on world: the flag is forced on (whatever the environment says) and the stamp is *value*."""
    with (
        patch("services.secret_binding._vault_read_enabled", return_value=True),
        patch("services.secret_binding.served_vault_stamp", AsyncMock(return_value=value)),
    ):
        yield


async def _version():
    with patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)):
        return await secret_binding.slack_token_version(OWNER, "sec-1")


@pytest.mark.asyncio
async def test_a_vault_only_rotation_changes_the_version_though_sqlite_is_unchanged():
    with _stamp("2026-01-01T00:00:00+00:00"):
        before = await _version()
    with _stamp("2026-02-01T00:00:00+00:00"):
        after = await _version()
    assert before != after
    assert before.startswith("v1|") and after.startswith("v1|")


@pytest.mark.asyncio
async def test_a_vault_only_rotation_makes_a_stored_binding_stop_holding():
    with _stamp("2026-01-01T00:00:00+00:00"):
        bound = await _version()
        with patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)):
            assert await secret_binding.binding_holds(OWNER, "sec-1", bound) is True
    with _stamp("2026-02-01T00:00:00+00:00"):
        with patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)):
            assert await secret_binding.binding_holds(OWNER, "sec-1", bound) is False


@pytest.mark.asyncio
async def test_a_vault_only_rotation_makes_a_cached_identity_verify_again():
    cache = {}

    async def get(key):
        return cache.get(key)

    async def set_(key, value, ex=None):
        cache[key] = value

    redis = SimpleNamespace(get=get, set=set_)
    load = AsyncMock(return_value={"token": "xoxp-1"})
    auth = AsyncMock(return_value=identity_module.SlackIdentity("T", "U"))
    with (
        patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=redis)),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
        patch.object(identity_module, "_auth_test", auth),
    ):
        with _stamp("2026-01-01T00:00:00+00:00"):
            await identity_module.confirm_slack_identity(OWNER, "sec-1")
            await identity_module.confirm_slack_identity(OWNER, "sec-1")
        assert auth.await_count == 1  # the second call was a cache hit
        with _stamp("2026-02-01T00:00:00+00:00"):
            rotated = await identity_module.confirm_slack_identity(OWNER, "sec-1")
    assert auth.await_count == 2
    assert rotated.secret_version.endswith("|2026-02-01T00:00:00+00:00")


@pytest.mark.asyncio
async def test_with_the_vault_read_flag_off_the_vault_part_is_empty_and_never_asked():
    stamp = AsyncMock(return_value="2026-01-01T00:00:00+00:00")
    with (
        patch("services.secret_binding._vault_read_enabled", return_value=False),
        patch("services.secret_binding.served_vault_stamp", stamp),
    ):
        assert await _version() == "v1|"
    stamp.assert_not_awaited()


def _vault(decrypt, row=None, legacy_ok=True, root_key=None):
    """Patches for the real stamp accessor: only the root key, the session, the row and the decrypt are faked."""

    @asynccontextmanager
    async def session():
        yield object()

    row = row or SimpleNamespace(updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    return (
        patch("autobot_shared.secrets_envelope.load_root_key", root_key or MagicMock(return_value=b"k" * 32)),
        patch("user_management.database.get_async_session_factory", return_value=session),
        patch.object(credential_read, "_imported_row", AsyncMock(return_value=row)),
        patch.object(credential_read, "_decrypt_imported", decrypt),
        patch.object(credential_read, "_legacy_allows_vault_copy", AsyncMock(return_value=legacy_ok)),
    )


async def _stamp_with(*patches):
    with contextlib.ExitStack() as stack:
        for each in patches:
            stack.enter_context(each)
        return await credential_read.served_vault_stamp("sec-1", OWNER)


@pytest.mark.asyncio
async def test_a_vault_copy_that_decrypts_contributes_its_stamp():
    assert await _stamp_with(*_vault(AsyncMock(return_value=b"xoxp-secret"))) == "2026-01-01T00:00:00+00:00"


@pytest.mark.asyncio
async def test_a_vault_copy_that_fails_to_decrypt_contributes_nothing_so_a_binding_made_while_it_decrypted_breaks():
    ok = await _stamp_with(*_vault(AsyncMock(return_value=b"xoxp-secret")))
    broken = await _stamp_with(*_vault(AsyncMock(return_value=None)))  # what _decrypt_imported returns on failure
    assert broken == "" and ok != broken


@pytest.mark.asyncio
async def test_the_decrypted_value_is_never_in_the_returned_version():
    with _stamp(await _stamp_with(*_vault(AsyncMock(return_value=b"xoxp-secret")))):
        version = await _version()
    assert "xoxp-secret" not in version


@pytest.mark.asyncio
async def test_the_stamp_is_empty_when_the_legacy_row_says_the_vault_copy_is_not_served():
    assert await _stamp_with(*_vault(AsyncMock(return_value=b"x"), legacy_ok=False)) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["root_key_unset", "no_imported_row"])
async def test_every_confirmed_not_served_path_of_the_stamp_accessor_returns_empty(case):
    decrypt = AsyncMock(return_value=b"x")
    unset = MagicMock(side_effect=RuntimeError("unset")) if case == "root_key_unset" else None
    patches = list(_vault(decrypt, root_key=unset))
    if case == "no_imported_row":
        patches.append(patch.object(credential_read, "_imported_row", AsyncMock(return_value=None)))
    assert await _stamp_with(*patches) == ""


def _down():
    return patch.object(credential_read, "_imported_row", AsyncMock(side_effect=OSError("down")))


@pytest.mark.asyncio
async def test_a_transient_vault_error_makes_the_stamp_raise_instead_of_reading_as_not_served():
    with pytest.raises(credential_read.VaultStoreUnavailable):
        await _stamp_with(*_vault(AsyncMock(return_value=b"x")), _down())


def _liveness_read_fails():
    """The vault copy decrypts, but the legacy row's liveness query fails (SQLite error)."""
    return (
        *_vault(AsyncMock(return_value=b"x"))[:-1],  # the real _legacy_allows_vault_copy runs
        patch("services.secrets_service.get_secrets_service", return_value=SimpleNamespace(db_path="unused.db")),
        patch.object(credential_read, "_legacy_row_is_live_sync", side_effect=sqlite3.OperationalError("locked")),
    )


@pytest.mark.asyncio
async def test_a_failed_liveness_read_makes_the_stamp_raise_not_read_as_a_changed_version():
    with pytest.raises(credential_read.VaultStoreUnavailable):
        await _stamp_with(*_liveness_read_fails())


@pytest.mark.asyncio
async def test_contrast_the_loader_keeps_its_fallback_on_a_failed_liveness_read():
    with contextlib.ExitStack() as stack:
        for each in _liveness_read_fails():
            stack.enter_context(each)
        assert await credential_read.load_imported_credential("sec-1", OWNER) is None


@pytest.mark.asyncio
async def test_a_transient_vault_error_makes_the_version_and_binding_check_raise_not_return_false():
    with (
        patch("services.secret_binding._vault_read_enabled", return_value=True),
        patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)),
        patch("services.secret_binding.served_vault_stamp", credential_read.served_vault_stamp),
        contextlib.ExitStack() as stack,
    ):
        for each in (*_vault(AsyncMock(return_value=b"x")), _down()):
            stack.enter_context(each)
        with pytest.raises(credential_read.VaultStoreUnavailable):
            await secret_binding.secret_version(OWNER, "sec-1")
        with pytest.raises(credential_read.VaultStoreUnavailable):
            await secret_binding.binding_holds(OWNER, "sec-1", "v1|")


@pytest.mark.asyncio
async def test_a_transient_vault_error_makes_the_slack_identity_unavailable_never_a_refusal():
    with (
        patch("services.secret_binding._vault_read_enabled", return_value=True),
        patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)),
        patch("services.secret_binding.served_vault_stamp", credential_read.served_vault_stamp),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        contextlib.ExitStack() as stack,
    ):
        for each in (*_vault(AsyncMock(return_value=b"x")), _down()):
            stack.enter_context(each)
        with pytest.raises(identity_module.SlackUnavailable):
            await identity_module.confirm_slack_identity(OWNER, "sec-1")


@pytest.mark.asyncio
async def test_a_transient_vault_error_leaves_a_target_unknown_not_dropped():
    from services.remote_approval_routing import RemoteTarget
    from services.remote_target_verification import TargetVerdict, target_verdict

    target = RemoteTarget("slack", "C1", ("U1",), bound_secret_id="sec-1", bound_owner_id=OWNER, bound_version="v1|")
    with (
        patch("services.secret_binding._vault_read_enabled", return_value=True),
        patch("services.secret_binding.get_secrets_service", return_value=_service(GOOD)),
        patch("services.secret_binding.served_vault_stamp", credential_read.served_vault_stamp),
        contextlib.ExitStack() as stack,
    ):
        for each in (*_vault(AsyncMock(return_value=b"x")), _down()):
            stack.enter_context(each)
        assert await target_verdict(target) is TargetVerdict.UNKNOWN


@pytest.mark.asyncio
async def test_load_still_falls_back_to_the_legacy_store_on_a_transient_vault_error():
    with contextlib.ExitStack() as stack:
        for each in (*_vault(AsyncMock(return_value=b"x")), _down()):
            stack.enter_context(each)
        assert await credential_read.load_imported_credential("sec-1", OWNER) is None
