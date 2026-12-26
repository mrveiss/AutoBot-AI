# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A save or rollback from a worker with an old cache does not undo another worker's change (#23716).

The other worker is a direct write to the file, which this process's caches do not see.
"""

from __future__ import annotations

import asyncio

import pytest
import yaml

from autobot_shared.secret_redaction import redact_nested
from config.loader import ENV_VAR_MAPPINGS
from config.manager import ConfigManager
from services import config_merge, config_service
from services.config_masks import MaskedValueError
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


def test_an_echoed_mask_does_not_restore_the_key_another_worker_replaced(manager, tmp_path):
    shown = redact_nested(ConfigService.get_full_config())
    _write(tmp_path, _file(_NEW))

    ConfigService.save_full_config({**shown, "ui": {"theme": "new"}})

    _old_key_is_gone_and_new_kept(tmp_path)


def test_a_mask_with_changed_surroundings_is_refused_by_the_key_name(manager, tmp_path):
    password = "-".join(["pw", "23716"])
    held = _file(_OLD)
    held["backend"]["llm"]["cloud"]["endpoint"] = f"https://user:{password}@api.example.test/v1"
    _write(tmp_path, held)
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
