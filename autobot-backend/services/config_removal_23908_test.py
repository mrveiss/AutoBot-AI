# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backend settings save merges; a key goes only when named, a stored credential not at all (#23908)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import settings_config
from api.user_management.dependencies import get_db_session
from autobot_shared.secret_redaction import redact_nested
from config.config_removal import ConfigRemovalRefused, refuse_credential_loss, state_after_save
from config.loader import ENV_VAR_MAPPINGS
from config.manager import ConfigManager
from initialization.config_file_handlers import register_config_file_handlers
from services import config_merge, config_service
from services.config_rollback import apply_snapshot
from services.config_service import ConfigService

_KEY = "dummy-" + "value-23908"  # pragma: allowlist secret
_BACKEND = {"timeout": 7, "extra": "x", "llm": {"cloud": {"api_key": _KEY, "model": "m"}}}


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """The real manager over ``tmp_path``; returns a reader of the stored backend section."""
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.dump({"backend": _BACKEND}), encoding="utf-8")
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    built = ConfigManager(config_dir=str(tmp_path))
    built.settings.use_redis_cache = False
    for module in (config_service, config_merge):
        monkeypatch.setattr(module, "config_manager", built)
    ConfigService.clear_cache()
    yield lambda: yaml.safe_load(path.read_text(encoding="utf-8"))["backend"]
    ConfigService.clear_cache()


def test_a_partial_save_keeps_every_key_it_leaves_out(stored):
    ConfigService.update_backend_settings({"timeout": 9})

    assert stored() == {**_BACKEND, "timeout": 9}


def test_an_explicit_removal_removes_only_the_named_key(stored):
    ConfigService.update_backend_settings({}, remove=[("extra",), ("llm", "cloud", "model")])

    assert stored() == {"timeout": 7, "llm": {"cloud": {"api_key": _KEY}}}


@pytest.mark.parametrize(
    "body,remove",
    [
        ({}, [("llm", "cloud", "api_key")]),
        ({}, [("llm",)]),
        ({"llm": {"cloud": {"api_key": ""}}}, []),
        ({"llm": {"cloud": {"api_key": None}}}, []),
        ({"llm": "none"}, []),
    ],
    ids=["the-key", "a-parent", "emptied", "nulled", "parent-replaced"],
)
def test_losing_a_stored_credential_is_refused_without_showing_it(stored, body, remove):
    with pytest.raises(ConfigRemovalRefused) as refusal:
        ConfigService.update_backend_settings(body, remove=remove)

    assert "backend.llm" in str(refusal.value) and _KEY not in str(refusal.value)
    assert stored() == _BACKEND


def test_a_credential_may_be_replaced_by_another(stored):
    other = "dummy-" + "other-23908"  # pragma: allowlist secret
    ConfigService.update_backend_settings({"llm": {"cloud": {"api_key": other}}})

    assert stored()["llm"]["cloud"] == {"api_key": other, "model": "m"}


def test_rolling_back_a_partial_save_removes_nothing_it_left_out(stored):
    before = redact_nested(_BACKEND)
    after = redact_nested(state_after_save(_BACKEND, {"timeout": 9}))

    apply_snapshot("system", "backend", after, before)

    assert stored() == {**_BACKEND, "timeout": 9}


def test_a_rollback_that_would_remove_a_credential_is_refused(stored):
    before = {"timeout": 7, "llm": {"cloud": {"api_key": "**********"}}}

    with pytest.raises(ConfigRemovalRefused):
        apply_snapshot("system", "backend", {"timeout": 9, "llm": {"cloud": {}}}, before)

    assert stored() == _BACKEND


@pytest.fixture
def client(stored, monkeypatch):
    revisions = MagicMock(return_value=MagicMock(create_revision=AsyncMock()))
    monkeypatch.setattr(settings_config, "ConfigRevisionService", revisions)

    async def _session():
        yield MagicMock()

    app = FastAPI()
    app.include_router(settings_config.router, prefix="/api/settings")
    app.dependency_overrides[get_db_session] = _session
    register_config_file_handlers(app)
    return TestClient(app), revisions.return_value.create_revision


def test_the_route_removes_named_keys_and_records_the_removal(client, stored):
    http, revision = client

    response = http.post("/api/settings/backend?remove=extra", json={"timeout": 9})

    assert response.status_code == 200, response.text
    assert "extra" not in stored() and stored()["timeout"] == 9
    recorded = revision.await_args.kwargs["after_config"]
    assert "extra" not in recorded and "llm" in recorded


@pytest.mark.parametrize("query", ["remove=llm.cloud.api_key", "remove=llm..model"])
def test_the_route_answers_a_refused_removal_with_400(client, stored, query):
    http, revision = client

    response = http.post(f"/api/settings/backend?{query}", json={})

    assert response.status_code == 400, response.text
    assert _KEY not in response.text
    assert stored() == _BACKEND
    revision.assert_not_awaited()


def _entry(name: str) -> dict:
    return {"name": name, "api_key": "dummy-" + name}  # pragma: allowlist secret


def test_replacing_a_list_entry_with_another_loses_the_first_ones_credential():
    with pytest.raises(ConfigRemovalRefused) as refusal:
        refuse_credential_loss({"hosts": [_entry("a")]}, {"hosts": [_entry("b")]})

    assert "hosts.name=a.api_key" in str(refusal.value)
    refuse_credential_loss({"hosts": [_entry("a"), _entry("b")]}, {"hosts": [_entry("b"), _entry("a")]})


@pytest.mark.parametrize(
    "held",
    [
        {"password_required": True},
        {"api_key": False},
        {"token_url": "https://auth.example.test/token"},
        {"redis_url": "redis://cache.example.test/0"},
        {"key_prefix": "autobot:"},
        {"authorization": {"enabled": True, "mode": "strict"}},
        {"keybindings": {"save": "ctrl+s"}},
    ],
    ids=lambda held: next(iter(held)),
)
def test_an_ordinary_setting_is_not_a_credential(held):
    refuse_credential_loss(held, {})


@pytest.mark.parametrize(
    "held",
    [{"apiKey": "dummy-k"}, {"endpoint": "https://user:dummy@api.example.test"}],  # pragma: allowlist secret
    ids=["one-word-name", "password-in-url"],
)
def test_a_credential_in_another_shape_is_still_one(held):
    with pytest.raises(ConfigRemovalRefused):
        refuse_credential_loss(held, {})


def test_removing_a_key_that_is_not_stored_is_refused(stored):
    with pytest.raises(ConfigRemovalRefused) as refusal:
        ConfigService.update_backend_settings({"timeout": 9}, remove=[("extr",)])

    assert "'extr'" in str(refusal.value)
    assert stored() == _BACKEND


@pytest.mark.parametrize("writer", ["full", "sync"])
@pytest.mark.parametrize("value", ["", None], ids=["emptied", "nulled"])
def test_a_full_save_does_not_lose_a_stored_credential(stored, writer, value):
    body = {"backend": {"llm": {"cloud": {"api_key": value}}}}
    settings_file = config_service.config_manager.settings_file
    settings_file.write_text(json.dumps({"backend": _BACKEND}), encoding="utf-8")

    with pytest.raises(ConfigRemovalRefused):
        if writer == "full":
            ConfigService.save_full_config(body)
        else:
            config_merge.merge_sync_into_settings(settings_file, body, ConfigService)

    assert stored() == _BACKEND
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {"backend": _BACKEND}


def test_the_full_config_route_removes_only_the_named_key(client, stored):
    http, revision = client

    response = http.post("/api/settings/config?remove=backend.extra", json={"backend": {"timeout": 9}})

    assert response.status_code == 200, response.text
    assert stored() == {"timeout": 9, "llm": _BACKEND["llm"]}
    recorded = revision.await_args.kwargs
    assert recorded["before_config"]["backend"]["extra"] == "x" and "extra" not in recorded["after_config"]["backend"]


def test_the_full_config_route_records_the_removal_of_a_key_no_page_shows(client, stored):
    http, revision = client
    path = config_service.config_manager.base_config_file
    path.write_text(yaml.dump({"backend": _BACKEND, "unlisted": {"old": 1, "kept": 2}}), encoding="utf-8")

    response = http.post("/api/settings/config?remove=unlisted.old", json={})

    assert response.status_code == 200, response.text
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["unlisted"] == {"kept": 2}
    recorded = revision.await_args.kwargs
    assert recorded["before_config"]["unlisted"] == {"old": 1, "kept": 2}
    assert recorded["after_config"]["unlisted"] == {"kept": 2}


def test_the_full_config_route_without_remove_removes_nothing(client, stored):
    http, _ = client

    response = http.post("/api/settings/config", json={"backend": {"timeout": 9}})

    assert response.status_code == 200, response.text
    assert stored() == {**_BACKEND, "timeout": 9}


@pytest.mark.parametrize("path", ["backend.llm.cloud.api_key", "backend.llm", "backend", "backend.extr"])
def test_the_full_config_route_refuses_a_credential_or_an_unknown_key(client, stored, path):
    http, revision = client

    response = http.post(f"/api/settings/config?remove={path}", json={"backend": {"timeout": 9}})

    assert response.status_code == 400, response.text
    assert _KEY not in response.text
    assert stored() == _BACKEND
    revision.assert_not_awaited()
