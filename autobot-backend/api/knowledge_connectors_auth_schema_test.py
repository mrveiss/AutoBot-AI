# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Guard tests for Issue #12221: connector credential keys must match auth_schema().

Two layers:
  1. Structural guard — for every real (network-backed) KB enterprise connector,
     assert the private attributes it reads from ``ConnectorConfig.config`` map
     1:1 onto the field names its own ``auth_schema()`` declares, so a
     schema-valid request can never leave the connector's real credential
     unset (the original #12221 bug).
  2. End-to-end guard — drive the real ``POST /knowledge_base/connectors``
     handler with ONLY auth_schema-declared credential keys, through the real
     ``ConnectorCredentialStore`` (encrypt -> sanitize -> persist -> decrypt ->
     merge) backed by an in-memory fake secrets backend, and assert the
     decrypted value that reaches the outbound HTTP call is the exact
     credential supplied — proving authentication actually works end-to-end
     without any network access (aiohttp is fully replaced).
"""

import dataclasses
import json
from contextlib import nullcontext
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from fastapi import BackgroundTasks

# #13702: create_connector derives the credential owner from the authenticated
# caller; a direct call must supply one or it 401s, same as a real request.
_TEST_USER = {"user_id": "admin-1"}

import knowledge.connectors.confluence  # noqa: F401 — register confluence
import knowledge.connectors.database  # noqa: F401 — register database (#22629)
import knowledge.connectors.gitlab  # noqa: F401 — register gitlab and gitea (#22629)
import knowledge.connectors.jira  # noqa: F401 — register jira
import knowledge.connectors.slack  # noqa: F401 — register slack
from api import _connector_auth_validation as cav
from api import knowledge_connectors as mod
from knowledge.connectors.confluence import ConfluenceConnector
from knowledge.connectors.credential_store import ConnectorCredentialStore
from knowledge.connectors.jira import JiraConnector
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.connectors.slack import SlackConnector
from knowledge.schemas.connectors import CreateConnectorRequest

# ---------------------------------------------------------------------------
# Structural guard: connector-read attrs <-> auth_schema() declared fields
# ---------------------------------------------------------------------------

# Maps each real connector class to {auth_schema field name: private attr it
# must populate}. Kept explicit (not derived) so a future rename of either
# side makes this test fail loudly instead of silently agreeing with itself.
_CONNECTOR_AUTH_ATTR_MAP = {
    SlackConnector: {"token": "_token"},
    ConfluenceConnector: {"username": "_email", "password": "_api_token"},
    JiraConnector: {"username": "_email", "password": "_api_token"},
}

_NON_AUTH_CONFIG = {
    SlackConnector: {"channel_ids": ["C1"]},
    ConfluenceConnector: {"base_url": "https://x.atlassian.net/wiki", "space_keys": ["ENG"]},
    JiraConnector: {"base_url": "https://x.atlassian.net", "project_keys": ["ABC"]},
}


@pytest.mark.parametrize("connector_cls", [SlackConnector, ConfluenceConnector, JiraConnector])
def test_connector_reads_declared_auth_schema_keys(connector_cls):
    """Guard against #12221 regressing: connector reads == auth_schema() keys.

    Builds a config containing ONLY the auth_schema()-declared field names
    (plus the connector's required non-auth config) and asserts every
    declared field lands on the attribute the connector's outbound HTTP
    calls actually use.
    """
    auth_cls = connector_cls.auth_schema()
    declared_fields = {f.name for f in dataclasses.fields(auth_cls)}
    attr_map = _CONNECTOR_AUTH_ATTR_MAP[connector_cls]

    assert declared_fields == set(attr_map), (
        "%s auth_schema() fields %s no longer match the expected credential "
        "keys %s — the connector's __init__ and its auth_schema() have "
        "drifted apart again (Issue #12221)." % (connector_cls.__name__, declared_fields, set(attr_map))
    )

    config = dict(_NON_AUTH_CONFIG[connector_cls])
    for field_name in declared_fields:
        config[field_name] = "value-for-%s" % field_name

    cfg = ConnectorConfig(
        connector_id="guard-1",
        connector_type=connector_cls.connector_type,
        name="Guard",
        config=config,
    )
    connector = connector_cls(cfg)
    for field_name, attr_name in attr_map.items():
        assert getattr(connector, attr_name) == "value-for-%s" % field_name


# ---------------------------------------------------------------------------
# End-to-end guard: create() -> encrypt -> decrypt -> real authenticated call
# ---------------------------------------------------------------------------

# Placeholder credential values only — never real tokens (Issue #12221 tests).
_FAKE_BOT_CREDENTIAL = "test-fake-bot-credential"
_FAKE_API_CREDENTIAL = "test-fake-api-credential"
_FAKE_USERNAME = "bot@example.com"


class _FakeSecretsService:
    """In-memory stand-in for SecretsService — no SQLite, no encryption keys."""

    def __init__(self) -> None:
        self._by_id: dict = {}
        self._next_id = 0

    def create_secret(self, name, secret_type, value, scope="general", created_by=None, secret_id=None, **_kwargs):
        self._next_id += 1
        secret_id = secret_id or "fake-secret-%d" % self._next_id
        self._by_id[secret_id] = {"value": value, "created_by": created_by}
        return {"id": secret_id}

    def get_secret(self, secret_id=None, include_value=True, accessed_by=None, **_kwargs):
        return self._by_id.get(secret_id)


class _FakeAsyncResponse:
    """Minimal async-context-manager response compatible with aiohttp usage."""

    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._body = body

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _FakeHttpClient:
    """Replaces the shared pooled client — records auth material, never dials out.

    Issue #12979 moved these connectors off per-request ``aiohttp.ClientSession``
    onto ``autobot_shared.http_client``. The seam is now
    ``get_http_client().tracked_request(method, url, **kwargs)``, which yields the
    response, so the stub only needs that one entry point instead of the previous
    per-verb ``get``/``post``/``request`` trio.
    """

    def __init__(self, capture: dict, body: dict, status: int = 200) -> None:
        self._capture = capture
        self._body = body
        self._status = status

    def tracked_request(self, method, url, headers=None, auth=None, **kwargs):
        self._capture["method"] = method
        self._capture["headers"] = headers
        self._capture["auth"] = auth
        return _FakeAsyncResponse(self._status, self._body)


def _basic(user: str, credential: str) -> str:
    return aiohttp.encode_basic_auth(user, credential, encoding="latin1")


async def _create_via_api(request: CreateConnectorRequest, http_client_patch_target: str, fake_client):
    """Drive the real create_connector() handler with a stubbed secrets backend."""
    secrets = _FakeSecretsService()
    store = ConnectorCredentialStore(secrets)
    saved = {}

    async def _fake_save(cfg):
        saved["cfg"] = cfg

    with (
        patch.object(mod, "get_credential_store", return_value=store),
        patch.object(cav, "get_credential_store", return_value=store),  # create writes the credential here
        patch.object(cav, "read_connector_record", AsyncMock(return_value=None)),
        patch("api._connector_sync_claim.connector_write_lease", lambda _connector_id: nullcontext()),
        patch.object(mod, "_save_connector", _fake_save),
        patch(http_client_patch_target, return_value=fake_client),
    ):
        result = await mod.create_connector(request, BackgroundTasks(), user=_TEST_USER)
    held = json.loads(secrets.get_secret(secret_id=saved["cfg"].secret_id)["value"])
    assert held and all(request.config[name] == value for name, value in held.items())
    return result, saved["cfg"]


@pytest.mark.asyncio
async def test_create_slack_schema_valid_credentials_authenticate():
    """A #12221-compliant Slack request round-trips the token through auth.test."""
    capture: dict = {}
    fake_client = _FakeHttpClient(capture, {"ok": True}, 200)
    req = CreateConnectorRequest(
        connector_type="slack",
        name="Guard Slack",
        config={"token": _FAKE_BOT_CREDENTIAL, "channel_ids": ["C1"]},
    )
    try:
        result, cfg = await _create_via_api(req, "knowledge.connectors.slack.get_http_client", fake_client)
        assert result["connector_id"] == cfg.connector_id
        assert capture["headers"]["Authorization"] == "Bearer %s" % _FAKE_BOT_CREDENTIAL
        # The credential is encrypted at rest — never echoed in the public config.
        assert "token" not in result["config"]
    finally:
        ConnectorRegistry.remove_instance(cfg.connector_id)


@pytest.mark.asyncio
async def test_create_confluence_schema_valid_credentials_authenticate():
    """A #12221-compliant Confluence request authenticates via BasicAuth(username, password)."""
    capture: dict = {}
    fake_client = _FakeHttpClient(capture, {"results": []}, 200)
    req = CreateConnectorRequest(
        connector_type="confluence",
        name="Guard Confluence",
        config={
            "base_url": "https://guard.atlassian.net/wiki",
            "username": _FAKE_USERNAME,
            "password": _FAKE_API_CREDENTIAL,
            "space_keys": ["ENG"],
        },
    )
    try:
        result, cfg = await _create_via_api(req, "knowledge.connectors.atlassian_base.get_http_client", fake_client)
        assert result["connector_id"] == cfg.connector_id
        assert capture["auth"] is None  # aiohttp's deprecated parameter
        assert capture["headers"] == {"Authorization": _basic(_FAKE_USERNAME, _FAKE_API_CREDENTIAL)}
        assert "password" not in result["config"]
    finally:
        ConnectorRegistry.remove_instance(cfg.connector_id)


@pytest.mark.asyncio
async def test_create_jira_schema_valid_credentials_authenticate():
    """A #12221-compliant Jira request authenticates via BasicAuth(username, password)."""
    capture: dict = {}
    fake_client = _FakeHttpClient(capture, {"accountId": "u1"}, 200)
    req = CreateConnectorRequest(
        connector_type="jira",
        name="Guard Jira",
        config={
            "base_url": "https://guard.atlassian.net",
            "username": _FAKE_USERNAME,
            "password": _FAKE_API_CREDENTIAL,
            "project_keys": ["ABC"],
        },
    )
    try:
        result, cfg = await _create_via_api(req, "knowledge.connectors.atlassian_base.get_http_client", fake_client)
        assert result["connector_id"] == cfg.connector_id
        assert capture["auth"] is None  # aiohttp's deprecated parameter
        assert capture["headers"] == {"Authorization": _basic(_FAKE_USERNAME, _FAKE_API_CREDENTIAL)}
        assert "password" not in result["config"]
    finally:
        ConnectorRegistry.remove_instance(cfg.connector_id)


# ---------------------------------------------------------------------------
# #22629: the Git and database forms, the update route, and what the API serves back
# ---------------------------------------------------------------------------


class _JsonResponse(_FakeAsyncResponse):
    content_type = "application/json"


class _GitHttpClient(_FakeHttpClient):
    def tracked_request(self, method, url, headers=None, **kwargs):
        self._capture["headers"] = headers
        return _JsonResponse(200, {})


_GIT_CASES = [
    ("gitlab", "gitlab_url", "https://gl.example.org", "knowledge.connectors.gitlab.get_http_client", "PRIVATE-TOKEN"),
    ("gitea", "gitea_url", "https://gt.example.org", "knowledge.connectors.gitlab.get_http_client", "Authorization"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,url_key,url,target,header", _GIT_CASES)
async def test_git_form_key_is_accepted_stored_by_name_and_authenticates(kind, url_key, url, target, header):
    """The form sends the auth schema's ``key``: no 422, the credential is in the store, the connector uses it."""
    capture: dict = {}
    req = CreateConnectorRequest(connector_type=kind, name="Guard", config={url_key: url, "key": _FAKE_API_CREDENTIAL})
    try:
        result, cfg = await _create_via_api(req, target, _GitHttpClient(capture, {}))
        assert _FAKE_API_CREDENTIAL in capture["headers"][header]
        assert cfg.secret_id and cfg.auth_type == "ApiKeyAuth"
        assert "key" not in cfg.config and "key" not in result["config"]
    finally:
        ConnectorRegistry.remove_instance(cfg.connector_id)


@pytest.mark.parametrize("kind,url_key,url", [("gitlab", "gitlab_url", "https://gl.example.org")])
def test_git_form_with_the_old_token_field_is_refused_by_the_schema(kind, url_key, url):
    from fastapi import HTTPException

    req = CreateConnectorRequest(connector_type=kind, name="Guard", config={url_key: url, "token": "x"})
    with pytest.raises(HTTPException) as caught:
        mod.validated_connector_auth(req)
    assert caught.value.status_code == 422 and "key" in caught.value.detail


@pytest.mark.asyncio
async def test_database_connection_string_goes_to_the_store_not_to_redis():
    from knowledge.connectors.database import DatabaseConnector

    conn = "postgresql://user:db-pass@host/db"  # pragma: allowlist secret
    req = CreateConnectorRequest(
        connector_type="database", name="Guard DB", config={"connection_string": conn, "query": "SELECT 1"}
    )

    async def _ok(self):
        return True

    with patch.object(DatabaseConnector, "test_connection", _ok):
        result, cfg = await _create_via_api(req, "knowledge.connectors.database.now_utc", None)
    ConnectorRegistry.remove_instance(cfg.connector_id)
    assert cfg.secret_id and cfg.auth_type == "ConnectionStringAuth"
    assert "connection_string" not in cfg.config and "connection_string" not in result["config"]


def _record(**overrides):
    from types import SimpleNamespace

    base = dict(connector_id="c1", connector_type="gitlab", owner_id="u1", secret_id=None, auth_type=None, config={})
    return SimpleNamespace(**{**base, **overrides})


class _RecordingStore:
    def __init__(self):
        self.calls: list = []

    async def rotate(self, secret_id, creds, owner_id):
        self.calls.append(("rotate", secret_id, sorted(creds)))

    async def store(self, connector_id, owner_id, auth_cls, config, secret_id=None):
        self.calls.append(("store", connector_id, sorted(config)))
        return secret_id, {}


async def _update_and_write(cav, cfg, req) -> None:
    """The route's order without the record store: plan, then write the credential (#23093)."""
    pending = await cav.apply_credential_update(cfg, req)
    cfg.config = req.config
    if pending is not None:
        await pending.apply()
        cfg.config = pending.final_config
    req.config = cfg.config


def _update(config):
    from types import SimpleNamespace

    return SimpleNamespace(config=config)


@pytest.mark.asyncio
async def test_update_rotates_a_new_key_and_never_writes_it_to_the_config():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(secret_id="s1", auth_type="ApiKeyAuth"), _update({"key": "v", "x": 1})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [("rotate", "s1", ["key"])] and req.config == {"x": 1}


@pytest.mark.asyncio
async def test_update_with_a_blank_key_keeps_the_stored_credential():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(secret_id="s1", auth_type="ApiKeyAuth"), _update({"key": "", "x": 1})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [] and req.config == {"x": 1}


@pytest.mark.asyncio
async def test_update_creates_the_store_entry_for_a_record_that_had_none():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(config={"key": "old-clear"}), _update({"key": "v"})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [("store", "c1", ["key"])] and req.config == {}
    assert cfg.secret_id == cav.reserved_secret_id("c1")


@pytest.mark.asyncio
async def test_update_without_a_new_key_never_loses_a_legacy_clear_text_copy():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(config={"key": "legacy-clear"}), _update({"x": 1})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [] and req.config == {"x": 1, "key": "legacy-clear"}


@pytest.mark.parametrize(
    "name",
    [
        "API_KEY",
        "Token",
        "api_token",
        "secret_key",
        "Authorization",
        "bearer_token",
        "passwd",
        "private_key",
        "client_key",
    ],
)
def test_the_served_config_drops_credential_aliases_in_any_case(name):
    from api import _connector_auth_validation as cav

    cfg = _record(config={name: "clear", "nested": [{name: "clear", "keep": 1}], "gitlab_url": "u"})
    assert cav.served_config(cfg) == {"nested": [{"keep": 1}], "gitlab_url": "u"}


def test_the_served_config_never_carries_a_credential_even_a_legacy_copy():
    from api import _connector_auth_validation as cav

    cfg = _record(config={"key": "legacy-clear", "gitlab_url": "https://gl.example.org"})
    assert cav.served_config(cfg) == {"gitlab_url": "https://gl.example.org"}
    assert mod._cfg_to_dict(_full_record(cfg))["config"] == {"gitlab_url": "https://gl.example.org"}


def _full_record(cfg):
    from datetime import datetime, timezone

    return ConnectorConfig(
        connector_id=cfg.connector_id,
        connector_type=cfg.connector_type,
        name="n",
        config=cfg.config,
        created_at=datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# #22629 review round: legacy aliases, nested config, no-schema types, validation, orphaned secrets
# ---------------------------------------------------------------------------


def test_the_served_config_drops_the_legacy_token_alias_of_a_git_connector():
    from api import _connector_auth_validation as cav

    cfg = _record(config={"token": "glpat-legacy", "gitlab_url": "https://gl.example.org"})
    assert cav.served_config(cfg) == {"gitlab_url": "https://gl.example.org"}


def test_the_served_config_drops_credentials_nested_in_source_config():
    from api import _connector_auth_validation as cav

    cfg = _record(
        connector_type="external_adapter",
        config={"entrypoint": "e", "source_config": {"host": "h", "password": "p", "opts": [{"api_key": "k", "n": 1}]}},
    )
    assert cav.served_config(cfg) == {"entrypoint": "e", "source_config": {"host": "h", "opts": [{"n": 1}]}}


def test_the_served_config_default_denies_credential_names_on_a_type_with_no_schema():
    from api import _connector_auth_validation as cav

    cfg = _record(connector_type="not_a_registered_type", config={"api_key": "k", "access_token": "t", "url": "u"})
    assert cav.served_config(cfg) == {"url": "u"}


@pytest.mark.asyncio
async def test_update_with_a_blank_key_keeps_a_legacy_token_alias_of_a_record_without_a_secret():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(config={"token": "legacy-clear"}), _update({"key": "  ", "x": 1})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [] and req.config == {"x": 1, "token": "legacy-clear"}


@pytest.mark.asyncio
async def test_update_treats_a_whitespace_only_key_as_blank():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(secret_id="s1", auth_type="ApiKeyAuth"), _update({"key": "   "})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == []


@pytest.mark.asyncio
async def test_update_with_a_secret_but_no_auth_type_rotates_it_and_never_creates_a_second_secret():
    from api import _connector_auth_validation as cav

    store, cfg, req = _RecordingStore(), _record(secret_id="s1", auth_type=None), _update({"key": "v"})
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cav, cfg, req)
    assert store.calls == [("rotate", "s1", ["key"])]
    assert (cfg.secret_id, cfg.auth_type) == ("s1", "ApiKeyAuth")


@pytest.mark.asyncio
async def test_update_validates_a_new_credential_against_the_auth_schema():
    from fastapi import HTTPException

    from api import _connector_auth_validation as cav

    store, cfg = _RecordingStore(), _record(connector_type="confluence")
    with patch.object(cav, "get_credential_store", return_value=store):
        with pytest.raises(HTTPException) as err:
            await cav.apply_credential_update(cfg, _update({"password": "p"}))
    assert err.value.status_code == 422 and store.calls == []
