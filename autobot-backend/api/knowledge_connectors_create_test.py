# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
create_connector API tests for the Google Drive surface (Issue #9003).

Verifies the create endpoint now accepts ``connector_type="gdrive"`` (previously
422'd because gdrive was absent from ``_SUPPORTED_TYPES``) and that an OAuth
``secret_id`` is attached by reference — never re-stored — with the bearer token
resolved at invocation time via ``get_access_token`` (ADR-007 §10).
"""

from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# #13702: create_connector derives the credential owner from the authenticated
# caller; a direct call must supply one or it 401s, same as a real request.
_TEST_USER = {"user_id": "admin-1"}
# The records the secrets store holds for the two OAuth-attach tests: filed by the caller, as ``store()`` does.
_HELD = {"sec-oauth-123": "admin-1", "sec-oauth-456": "admin-1"}
from fastapi import BackgroundTasks, HTTPException

import knowledge.connectors.gdrive  # noqa: F401 — register gdrive
import knowledge.connectors.onedrive  # noqa: F401 — register onedrive
from api import knowledge_connectors as mod
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.schemas.connectors import CreateConnectorRequest


def _secrets_service_holding(records: dict):
    """A secrets service whose store holds *records* (secret_id -> created_by), as ``store()`` files them (#13710).

    Create now verifies the attached secret exists and was filed by the caller, so a test must hold a real record.
    """

    def _get_secret(secret_id=None, **_):
        owner = records.get(secret_id)
        return None if owner is None else {"id": secret_id, "name": f"connector:{secret_id}:auth", "created_by": owner}

    return MagicMock(get_secret=MagicMock(side_effect=_get_secret))


def test_gdrive_registered_and_supported():
    """gdrive is reachable: registered class is non-None and in supported types."""
    assert "gdrive" in mod._SUPPORTED_TYPES
    assert ConnectorRegistry.get_registered_class("gdrive") is not None


def test_onedrive_registered_and_supported():
    """onedrive is reachable: registered class is non-None and in supported types."""
    assert "onedrive" in mod._SUPPORTED_TYPES
    assert ConnectorRegistry.get_registered_class("onedrive") is not None


@pytest.mark.asyncio
async def test_create_rejects_unknown_type():
    """An unregistered connector_type still 422s."""
    req = CreateConnectorRequest(connector_type="no_such_type", name="x")
    with pytest.raises(HTTPException) as exc:
        await mod.create_connector(req, BackgroundTasks(), user=_TEST_USER)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_create_gdrive_with_oauth_secret_attaches_by_reference():
    """gdrive create with a secret_id attaches it, skips store, resolves token via OAuth."""
    req = CreateConnectorRequest(
        connector_type="gdrive",
        name="My Drive",
        config={"source_type": "mydrive", "sync_subfolders": True},
        secret_id="sec-oauth-123",
    )

    store = MagicMock()
    store.store = AsyncMock()  # must NOT be called when secret_id is supplied
    store.get_access_token = AsyncMock(return_value="live-access-token")

    healthy_instance = MagicMock()
    healthy_instance.test_connection = AsyncMock(return_value=True)

    saved = {}

    async def _fake_save(cfg):
        saved["cfg"] = cfg

    with (
        patch("services.secrets_service.get_secrets_service", return_value=_secrets_service_holding(_HELD)),
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=healthy_instance)),
        patch.object(mod, "_save_connector", _fake_save),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        result = await mod.create_connector(req, BackgroundTasks(), user=_TEST_USER)

    # secret attached by reference; credentials never re-stored.
    store.store.assert_not_called()
    cfg = saved["cfg"]
    assert cfg.secret_id == "sec-oauth-123"
    assert cfg.auth_type == mod._OAUTH_AUTH_TYPE
    assert cfg.connector_type == "gdrive"
    # OAuth resolver produced a live access token for the connection test.
    # #13702: owner is the authenticated caller now, not a shared "system"
    # literal — two admins previously collided on the same owner_id.
    store.get_access_token.assert_awaited_once_with("sec-oauth-123", "admin-1")
    assert result["connector_id"]
    # secret_id is internal — never echoed in the public config.
    assert "secret_id" not in result["config"]


@pytest.mark.asyncio
async def test_create_onedrive_with_oauth_secret_attaches_by_reference():
    """onedrive create with a secret_id attaches it, skips store, resolves token via OAuth."""
    req = CreateConnectorRequest(
        connector_type="onedrive",
        name="My OneDrive",
        config={"source_type": "onedrive", "sync_subfolders": True},
        secret_id="sec-oauth-456",
    )

    store = MagicMock()
    store.store = AsyncMock()  # must NOT be called when secret_id is supplied
    store.get_access_token = AsyncMock(return_value="live-access-token")

    healthy_instance = MagicMock()
    healthy_instance.test_connection = AsyncMock(return_value=True)

    saved = {}

    async def _fake_save(cfg):
        saved["cfg"] = cfg

    with (
        patch("services.secrets_service.get_secrets_service", return_value=_secrets_service_holding(_HELD)),
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=healthy_instance)),
        patch.object(mod, "_save_connector", _fake_save),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        result = await mod.create_connector(req, BackgroundTasks(), user=_TEST_USER)

    # secret attached by reference; credentials never re-stored.
    store.store.assert_not_called()
    cfg = saved["cfg"]
    assert cfg.secret_id == "sec-oauth-456"
    assert cfg.auth_type == mod._OAUTH_AUTH_TYPE
    assert cfg.connector_type == "onedrive"
    # OAuth resolver produced a live access token for the connection test.
    # #13702: owner is the authenticated caller now, not a shared "system"
    # literal — two admins previously collided on the same owner_id.
    store.get_access_token.assert_awaited_once_with("sec-oauth-456", "admin-1")
    assert result["connector_id"]
    # secret_id is internal — never echoed in the public config.
    assert "secret_id" not in result["config"]


@pytest.mark.asyncio
async def test_oauth_full_config_injects_token_into_bearer_field():
    """OAuth resolution injects the access token into BearerAuth's sensitive field."""
    from autobot_shared.auth import BearerAuth
    from knowledge.connectors.models import ConnectorConfig

    cfg = ConnectorConfig(
        connector_id="c1",
        connector_type="gdrive",
        name="g",
        config={"source_type": "mydrive"},
        secret_id="sec-1",
        auth_type=mod._OAUTH_AUTH_TYPE,
        owner_id="user-1",
    )
    store = MagicMock()
    store.get_access_token = AsyncMock(return_value="tok-abc")
    with patch.object(mod, "get_credential_store", return_value=store):
        full = await mod._oauth_full_config(cfg, BearerAuth, "user-1")
    assert full["token"] == "tok-abc"
    assert full["source_type"] == "mydrive"
    store.get_access_token.assert_awaited_once_with("sec-1", "user-1")


def _oauth_create_request():
    """A create request that attaches an existing OAuth secret by reference."""
    return mod.CreateConnectorRequest(
        connector_type="gdrive",
        name="My Drive",
        config={"source_type": "mydrive", "sync_subfolders": True},
        secret_id="sec-oauth-123",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_dict,expected_owner",
    [
        ({"user_id": "admin-1"}, "admin-1"),
        # get_current_user does not guarantee user_id: SLM-minted JWTs carry
        # ``sub``, and the internal-API-key path returns only ``username``.
        ({"sub": "admin-sub", "username": "alice"}, "admin-sub"),
        ({"username": "service:slm", "role": "admin", "service": True}, "service:slm"),
    ],
)
async def test_connector_owner_is_the_authenticated_caller(user_dict, expected_owner):
    """#13702: distinct callers must not collide on a shared "system" owner.

    ``_require_owner`` (#13628) compares the stored ``created_by`` against the
    caller's ``owner_id``. When every ownerless create minted the literal
    "system", two distinct admins passed each other's ownership check — the
    guard worked exactly as designed and was handed the wrong identity.
    """
    held = {"sec-oauth-123": expected_owner}
    store = MagicMock()
    store.store = AsyncMock()
    store.get_access_token = AsyncMock(return_value="live-access-token")
    healthy = MagicMock()
    healthy.test_connection = AsyncMock(return_value=True)

    with (
        patch("services.secrets_service.get_secrets_service", return_value=_secrets_service_holding(held)),
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=healthy)),
        patch.object(mod, "_save_connector", AsyncMock()),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        await mod.create_connector(_oauth_create_request(), BackgroundTasks(), user=user_dict)

    seen = store.get_access_token.await_args[0][1]
    assert seen == expected_owner, f"owner was {seen!r}, expected {expected_owner!r}"
    assert seen != "system", "shared literal owner reintroduced"


@pytest.mark.asyncio
async def test_connector_create_refuses_a_caller_with_no_identity():
    """#13702: no identity means no owner — refuse rather than invent one."""
    store = MagicMock()
    store.get_access_token = AsyncMock(return_value="tok")
    healthy = MagicMock()
    healthy.test_connection = AsyncMock(return_value=True)

    with (
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=healthy)),
        patch.object(mod, "_save_connector", AsyncMock()),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        with pytest.raises(HTTPException) as exc:
            await mod.create_connector(_oauth_create_request(), BackgroundTasks(), user={"role": "admin"})
    assert exc.value.status_code == 401


async def _create_web_crawler(**fields) -> tuple[dict, BackgroundTasks]:
    req = CreateConnectorRequest(
        connector_type="web_crawler", name="Site", config={"start_urls": ["https://example.com"]}, **fields
    )
    healthy = MagicMock(test_connection=AsyncMock(return_value=True))
    tasks = BackgroundTasks()
    with (
        patch.object(mod, "_load_or_create_instance", AsyncMock(return_value=healthy)),
        patch.object(mod, "_save_connector", AsyncMock()),
        patch.object(mod, "_maybe_schedule", AsyncMock()),
    ):
        return await mod.create_connector(req, tasks, user=_TEST_USER), tasks


@pytest.mark.asyncio
async def test_creating_a_connector_enqueues_one_full_sync():
    """#19714: through the same path as the Sync button, and not incremental."""
    result, tasks = await _create_web_crawler()
    assert result["sync_started"] is True
    assert [(t.func, t.args[1]) for t in tasks.tasks] == [(mod._run_sync_background, False)]
    assert tasks.tasks[0].args[0] == result["connector_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{"sync_now": False}, {"enabled": False}], ids=["sync-now-off", "disabled"])
async def test_contrast_nothing_is_enqueued(fields: dict):
    result, tasks = await _create_web_crawler(**fields)
    assert result["sync_started"] is False and tasks.tasks == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failing, stage",
    [("_cfg_with_credentials", "credentials"), ("_load_or_create_instance", "starting"), ("sync", "fetching")],
)
async def test_a_failed_sync_leaves_a_history_entry(failing: str, stage: str):
    """#19714: the panel opened after create has something to show, without the exception's text."""
    boom = RuntimeError("secret detail") if failing != "_cfg_with_credentials" else HTTPException(500, "secret detail")
    instance = MagicMock(sync=AsyncMock(side_effect=boom if failing == "sync" else None))
    patches = {
        "_load_connector": AsyncMock(return_value=MagicMock(connector_type="web_crawler")),
        "_cfg_with_credentials": AsyncMock(side_effect=boom if failing == "_cfg_with_credentials" else None),
        "_load_or_create_instance": AsyncMock(
            return_value=instance, side_effect=boom if failing == "_load_or_create_instance" else None
        ),
        "_append_history": AsyncMock(),
    }
    lease = patch("api._connector_sync_claim.connector_write_lease", lambda _connector_id: nullcontext())
    with patch.multiple(mod, **patches), lease:
        # The body under the lease (#20556), as the route runs it once its claim is held.
        await mod._run_sync_background.__wrapped__("c1", False)
    entry = patches["_append_history"].await_args.args[1]
    assert entry["status"] == "failed" and stage in entry["errors"][0]
    assert "secret detail" not in str(entry)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [{}, {"sec-oauth-123": "someone-else"}, {"sec-oauth-123": ""}])
async def test_create_refuses_a_secret_the_caller_does_not_own(held):
    """#13710: a missing, foreign or ownerless secret is a fixed 400 and nothing is saved."""
    save = AsyncMock()
    with (
        patch("services.secrets_service.get_secrets_service", return_value=_secrets_service_holding(held)),
        patch.object(mod, "_save_connector", save),
        pytest.raises(HTTPException) as exc,
    ):
        await mod.create_connector(_oauth_create_request(), BackgroundTasks(), user=_TEST_USER)
    assert exc.value.status_code == 400 and exc.value.detail == "secret cannot be attached to this connector"
    save.assert_not_awaited()
