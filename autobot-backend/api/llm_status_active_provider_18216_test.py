# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM status routes report the saved ``backend.llm`` settings, and no credential (#18216)."""

import json

import pytest

import api.llm as llm_api
from config.model_config import resolve_active_llm
from config.settings_merge_test import _manager
from services import config_service

_HELD = "held-" + "marker"  # built at runtime: not a literal credential
_URL = f"https://user:{_HELD}@models.example:8443/v1/{_HELD}/x;k={_HELD}?sig={_HELD}&api_key={_HELD}#k={_HELD}"


def _cloud() -> dict:
    entry = {"selected_model": "model-c", "api_key": _HELD, "api_key_ref": _HELD, "endpoint": _URL}
    return {"provider_type": "cloud", "cloud": {"provider": "anthropic", "providers": {"anthropic": entry}}}


def _local() -> dict:
    entry = {"selected_model": "model-l", "endpoint": _URL}
    return {"provider_type": "local", "local": {"provider": "lmstudio", "providers": {"lmstudio": entry}}}


async def _status(tmp_path, monkeypatch, llm: dict) -> tuple:
    manager = _manager(tmp_path, {"backend": {"llm": llm}} if llm else {})
    monkeypatch.setattr(config_service, "config_manager", manager)
    route = getattr(llm_api.get_comprehensive_llm_status, "__wrapped__", llm_api.get_comprehensive_llm_status)
    response = await route(current_user={"username": "u", "role": "user"})
    assert response.status_code == 200
    return json.loads(response.body), response.body.decode(), resolve_active_llm(manager.get_llm_config())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm, kind, name",
    [(_local(), "local", "lmstudio"), (_cloud(), "cloud", "anthropic"), ({}, "local", "ollama")],
    ids=["local", "cloud", "empty"],
)
async def test_the_status_route_reports_the_saved_selection(tmp_path, monkeypatch, llm, kind, name) -> None:
    body, text, (provider, model) = await _status(tmp_path, monkeypatch, llm)

    assert body["provider_type"] == kind and provider == name
    assert body["active_provider"] == {"type": kind, "name": provider, "model": model}
    assert _HELD not in text
    entries = body["providers"]["local"] | body["providers"]["cloud"]
    if llm:
        assert entries[name]["endpoint"] == "https://models.example:8443"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm, kind, status",
    [
        (_local(), "local", "configured"),
        (_cloud(), "cloud", "configured"),
        ({}, "local", "configured"),
        ({"provider_type": "cloud"}, "cloud", "disconnected"),
    ],
    ids=["local", "cloud", "empty", "cloud-without-model"],
)
async def test_the_quick_status_reports_the_saved_selection(tmp_path, monkeypatch, llm, kind, status) -> None:
    manager = _manager(tmp_path, {"backend": {"llm": llm}} if llm else {})
    monkeypatch.setattr(config_service, "config_manager", manager)
    route = getattr(llm_api.get_quick_llm_status, "__wrapped__", llm_api.get_quick_llm_status)

    body = json.loads((await route(current_user={"username": "u", "role": "user"})).body)

    model = resolve_active_llm(manager.get_llm_config())[1]
    assert (body["provider_type"], body["model"], body["status"]) == (kind, model, status)
    assert _HELD not in json.dumps(body)


@pytest.mark.parametrize(
    "saved, shown",
    [
        ("http://[::1]:8080/v1", "http://[::1]:8080"),
        ("https://models.example", "https://models.example"),
        ("models.example/v1", ""),
        ("https://models.example:port/", ""),
        (None, ""),
    ],
)
def test_an_endpoint_is_shown_as_its_address_only(saved, shown) -> None:
    assert llm_api._endpoint_address(saved) == shown
