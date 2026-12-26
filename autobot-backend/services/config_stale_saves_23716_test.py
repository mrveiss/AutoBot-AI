# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A save or rollback from a worker with an old cache does not undo another worker's change (#23716).

The other worker is a direct write to the file, which this process's caches do not see.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import settings_config
from api.settings import router
from api.user_management.dependencies import get_db_session
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, redact_nested
from config.loader import ENV_VAR_MAPPINGS
from config.manager import ConfigManager
from services import config_merge, config_service
from services.config_masks import MaskedValueError, restore_masks
from services.config_rollback import apply_snapshot
from services.config_service import ConfigService

# Built here, so no scanner reads them as credentials.
_OLD = "-".join(["sk", "live", "old", "23716"])
_NEW = "-".join(["sk", "live", "new", "23716"])


def _file(key: str, **backend) -> dict:
    llm = {"cloud": {"provider": "openai", "api_key": key}}
    return {"backend": {"llm": llm, "timeout": 7, **backend}}


def _write(tmp_path, data: dict) -> None:
    (tmp_path / "config.yaml").write_text(yaml.dump(data), encoding="utf-8")


def _stored(tmp_path) -> dict:
    return yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def manager(tmp_path, monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    _write(tmp_path, _file(_OLD, extra="x"))
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    built = ConfigManager(config_dir=str(tmp_path))
    built.settings.use_redis_cache = False
    for module in (config_service, config_merge):
        monkeypatch.setattr(module, "config_manager", built)
    monkeypatch.setattr("config.config_manager", built, raising=False)
    ConfigService.clear_cache()
    yield built
    ConfigService.clear_cache()


def _old_key_is_gone_and_new_kept(tmp_path) -> None:
    assert _OLD not in (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert _stored(tmp_path)["backend"]["llm"]["cloud"]["api_key"] == _NEW


def test_a_patch_save_does_not_write_a_cached_key_back(manager, tmp_path):
    from api.settings import _persist_telemetry_patch

    ConfigService.get_full_config()  # this worker caches the view with the old key
    _write(tmp_path, _file(_NEW))

    asyncio.run(_persist_telemetry_patch({"first_run_prompt_shown": True}, None, "admin"))

    _old_key_is_gone_and_new_kept(tmp_path)


def _settings_client(monkeypatch) -> TestClient:
    """The real settings routes over this worker's ``ConfigService``; only the audit row is faked."""

    async def _no_session():
        yield MagicMock()

    revisions = MagicMock(return_value=MagicMock(create_revision=AsyncMock()))
    monkeypatch.setattr(settings_config, "ConfigRevisionService", revisions)
    app = FastAPI()
    app.include_router(router, prefix="/api/settings")
    app.dependency_overrides[get_db_session] = _no_session
    return TestClient(app)


def test_an_echoed_mask_does_not_restore_the_key_another_worker_replaced(manager, tmp_path, monkeypatch):
    client = _settings_client(monkeypatch)
    shown = client.get("/api/settings/").json()  # this worker now caches the view with the old key
    _write(tmp_path, _file(_NEW))

    response = client.post("/api/settings/", json={**shown, "ui": {"theme": "new"}})

    assert response.status_code == 200, response.text
    _old_key_is_gone_and_new_kept(tmp_path)


def _url(password: str, path: str = "v1") -> str:
    return f"https://user:{password}@api.example.test/{path}"


@pytest.mark.parametrize("entity", ["settings", "backend"])
def test_an_old_revision_still_rolls_back_after_a_url_changed(manager, tmp_path, entity):
    old, new = "-".join(["pw", "old"]), "-".join(["pw", "new"])
    before = {"timeout": 7, "llm": {"endpoint": _url(old)}}
    after = {**redact_nested(before), "timeout": 9}  # the page sends the URL back masked
    if entity == "settings":
        before, after = {"backend": before}, {"backend": after}
    _write(tmp_path, {"backend": {"timeout": 7, "llm": {"endpoint": _url(new, "v2")}}})  # changed since

    apply_snapshot("system", entity, after, before)

    assert _stored(tmp_path)["backend"]["timeout"] == 9
    assert _stored(tmp_path)["backend"]["llm"]["endpoint"] == _url(new, "v2")


def _hosts(*names: str) -> list:
    return [{"name": name, "password": "-".join(["pw", name])} for name in names]


@pytest.mark.parametrize("kept", [("b", "a", "c"), ("b", "c")], ids=["reordered", "removed"])
def test_a_list_item_keeps_its_own_hidden_value(kept):
    live = {"hosts": _hosts("a", "b", "c")}
    shown = {item["name"]: item for item in redact_nested(live)["hosts"]}

    restored = restore_masks({"hosts": [shown[name] for name in kept]}, live)

    assert restored["hosts"] == _hosts(*kept)


def test_a_list_item_with_no_safe_match_is_refused_not_given_a_neighbours_value():
    live = {"hosts": _hosts("a", "b")}
    renamed = {**redact_nested(live)["hosts"][0], "name": "z"}

    with pytest.raises(MaskedValueError) as refusal:
        restore_masks({"hosts": [renamed]}, live)

    assert "hosts.0.password" in str(refusal.value)


def test_a_name_taken_over_from_a_removed_item_does_not_take_its_hidden_value():
    live = {"hosts": [{**item, "host": f"{item['name']}.example.test"} for item in _hosts("a", "b")]}
    first = redact_nested(live)["hosts"][0]

    assert restore_masks({"hosts": [first]}, live) == {"hosts": live["hosts"][:1]}
    with pytest.raises(MaskedValueError):
        restore_masks({"hosts": [{**first, "name": "b"}]}, live)  # "b" removed, "a" renamed to it


def test_a_sync_response_masks_what_was_stored(manager, tmp_path, monkeypatch):
    monkeypatch.setattr("constants.path_constants.PATH", SimpleNamespace(PROJECT_ROOT=tmp_path))
    revisions = MagicMock(return_value=MagicMock(create_revision=AsyncMock()))
    monkeypatch.setattr("api.settings.ConfigRevisionService", revisions)
    client = _settings_client(monkeypatch)

    def _sync(key: str) -> dict:
        llm = {"unified": {"cloud": {"api_key": key}}}  # as a page is shown it
        body = {"settings": {"backend": {"timeout": 9, "llm": llm}}}
        response = client.post("/api/settings/sync", json=body)
        assert response.status_code == 200, response.text
        assert _OLD not in response.text and _NEW not in response.text
        return response.json()["changed"]

    key_path = "backend.llm.unified.cloud.api_key"
    changed = _sync(REDACTED_PLACEHOLDER)  # the key sent back as it was shown
    assert changed["backend.timeout"] == {"before": 7, "after": 9}
    assert key_path not in changed
    assert _sync(_NEW)[key_path] == {"before": REDACTED_PLACEHOLDER, "after": REDACTED_PLACEHOLDER}


def test_strings_that_read_alike_are_not_told_apart_by_position():
    live = {"urls": [_url("one"), _url("two"), "https://spare.example.test"]}
    shown = redact_nested(live)["urls"]

    assert restore_masks({"urls": list(shown)}, live) == live  # sent back as shown
    with pytest.raises(MaskedValueError):
        restore_masks({"urls": [shown[1], shown[2]]}, live)


def test_a_mask_with_changed_surroundings_is_refused_by_the_key_name(manager, tmp_path):
    password = "-".join(["pw", "23716"])
    held = _file(_OLD)
    held["backend"]["llm"]["cloud"]["endpoint"] = f"https://user:{password}@api.example.test/v1"
    _write(tmp_path, held)
    manager.reload()
    ConfigService.clear_cache()
    shown = redact_nested(ConfigService.get_full_config())
    cloud = shown["backend"]["llm"]["unified"]["cloud"]
    cloud["endpoint"] = cloud["endpoint"].replace("api.example.test", "other.example.test")
    before = (tmp_path / "config.yaml").read_bytes()

    with pytest.raises(MaskedValueError) as refusal:
        ConfigService.save_full_config(shown)

    assert "backend.llm.unified.cloud.endpoint" in str(refusal.value)
    assert password not in str(refusal.value) and "other.example.test" not in str(refusal.value)
    assert (tmp_path / "config.yaml").read_bytes() == before


def test_a_backend_rollback_removes_what_the_revision_removed(manager, tmp_path):
    apply_snapshot("system", "backend", {"timeout": 7}, {"timeout": 7, "extra": "x"})

    assert "extra" not in _stored(tmp_path)["backend"]
    assert _stored(tmp_path)["backend"]["llm"]["cloud"]["api_key"] == _OLD


def test_a_backend_rollback_keeps_what_another_worker_changed(manager, tmp_path):
    ConfigService.get_backend_settings()  # cached before the other worker writes
    _write(tmp_path, _file(_NEW, extra="x"))

    apply_snapshot("system", "backend", {"timeout": 9}, {"timeout": 7})

    assert _stored(tmp_path)["backend"]["timeout"] == 9
    _old_key_is_gone_and_new_kept(tmp_path)
