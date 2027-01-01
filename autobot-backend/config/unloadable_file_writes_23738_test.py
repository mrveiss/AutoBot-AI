# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No writer replaces settings.json or config.yaml while the file cannot be loaded (#23738).

The save raises an error naming the file, the file stays byte-identical, and the same save works once
the file is repaired. A missing file is not a failure. The routes answer with that error.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from config import sync_ops
from config.loader import ENV_VAR_MAPPINGS, ConfigFileUnloadableError
from config.manager import ConfigManager
from config.settings_merge import merge_into_settings_file
from initialization.config_file_handlers import register_config_file_handlers
from services import config_merge, config_service

_Service = config_service.ConfigService


def _nested(levels: int) -> dict:
    value: dict = {"leaf": 1}
    for _ in range(levels):
        value = {"k": value}
    return value


_BROKEN_YAML = {"syntax": "ui: [\n", "not-a-mapping": "- ui\n", "too-deep": json.dumps(_nested(12))}
_BROKEN_JSON = {"syntax": "{not json", "not-a-mapping": "[1]", "too-deep": json.dumps(_nested(12))}
_REPAIRED = json.dumps({"ui": {"theme": "repaired"}, "custom": {"keep": 1}})  # JSON is YAML too
#: These write the caller's content over the whole file, so keys it does not carry are gone by design.
_REPLACES_WHOLE = {"save_config_async", "save_config_to_file", "save_full_config-replace"}


def _save_async(config_type):
    return lambda manager: asyncio.run(manager.save_config_async(config_type, {"ui": {"theme": "new"}}))


def _save_settings(manager):
    manager.set_nested("ui.theme", "new")
    manager.save_settings()


_YAML_WRITERS = {
    "save_config_to_yaml": lambda manager: manager.save_config_to_yaml(),
    "update_llm_model": lambda manager: manager.update_llm_model("new"),
    "save_config_async": _save_async("main"),
    "save_config_to_file": lambda manager: _Service._save_config_to_file({"ui": {"theme": "new"}}),
    "save_full_config": lambda manager: _Service.save_full_config({"ui": {"theme": "new"}}),
    "save_full_config-replace": lambda manager: _Service.save_full_config({"ui": {"theme": "new"}}, merge=False),
    "update_backend_settings": lambda manager: _Service.update_backend_settings({"timeout": 5}),
    "update_redis_config": lambda manager: _Service.update_redis_config({"type": "local"}),
}
_JSON_WRITERS = {
    "save_settings": _save_settings,
    "sync": lambda manager: merge_into_settings_file(manager.settings_file, {"ui": {"theme": "new"}}),
    "save_config_async": _save_async("settings"),
}


def _cases(file_name, writers, broken):
    return [
        pytest.param(file_name, write, content, id=f"{file_name}-{name}-{kind}")
        for name, write in writers.items()
        for kind, content in broken.items()
    ]


_CASES = _cases("config.yaml", _YAML_WRITERS, _BROKEN_YAML) + _cases("settings.json", _JSON_WRITERS, _BROKEN_JSON)
_WRITERS = [pytest.param("config.yaml", write, id=name) for name, write in _YAML_WRITERS.items()] + [
    pytest.param("settings.json", write, id=f"settings-{name}") for name, write in _JSON_WRITERS.items()
]
_KEEPING_WRITERS = [
    pytest.param(file_name, write, id=f"{file_name}-{name}")
    for file_name, writers in (("config.yaml", _YAML_WRITERS), ("settings.json", _JSON_WRITERS))
    for name, write in writers.items()
    if name not in _REPLACES_WHOLE
]


@pytest.fixture
def manager(tmp_path, monkeypatch):
    """A config manager over two good files in ``tmp_path``, also the one ``ConfigService`` writes through."""
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text(_REPAIRED, encoding="utf-8")
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    built = ConfigManager(config_dir=str(tmp_path))
    built.settings.use_redis_cache = False
    for module in (config_service, config_merge):  # the consumers' own names (#13083)
        monkeypatch.setattr(module, "config_manager", built)
    _Service.clear_cache()
    yield built
    _Service.clear_cache()


def _on_disk(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _load_broken_then_repair(manager, tmp_path, repaired: dict) -> None:
    """This process loads a broken config.yaml, so memory holds the defaults; then the user repairs it."""
    (tmp_path / "config.yaml").write_text(_BROKEN_YAML["syntax"], encoding="utf-8")
    manager.reload()
    (tmp_path / "config.yaml").write_text(json.dumps(repaired), encoding="utf-8")


@pytest.mark.parametrize("file_name,write,content", _CASES)
def test_a_file_that_cannot_be_loaded_is_left_as_it_is(manager, tmp_path, file_name, write, content):
    """Broken after this process loaded it, so only the file on disk can say so."""
    target = tmp_path / file_name
    target.write_text(content, encoding="utf-8")
    other = tmp_path / ("settings.json" if file_name == "config.yaml" else "config.yaml")
    other_before = other.read_bytes()

    with pytest.raises(ConfigFileUnloadableError) as refusal:
        write(manager)

    assert target.read_bytes() == content.encode("utf-8")
    assert other.read_bytes() == other_before  # nothing half-saved
    assert file_name in str(refusal.value)
    assert str(tmp_path) not in str(refusal.value)


@pytest.mark.parametrize("file_name,write", _WRITERS)
def test_saving_works_again_once_the_file_is_repaired(manager, tmp_path, file_name, write):
    target = tmp_path / file_name
    target.write_text("{not: [valid", encoding="utf-8")
    with pytest.raises(ConfigFileUnloadableError):
        write(manager)

    target.write_text(_REPAIRED, encoding="utf-8")
    write(manager)

    assert target.read_text(encoding="utf-8") != _REPAIRED


@pytest.mark.parametrize("file_name,write", _WRITERS)
def test_a_missing_file_is_written(manager, tmp_path, file_name, write):
    (tmp_path / file_name).unlink()

    write(manager)

    assert (tmp_path / file_name).exists()


_USER_FILE = {"custom": {"keep": 1}, "chat": {"max_messages": 7}, "backend": {"timeout": 7}}
_AFTER_A_FAILED_LOAD = {
    "save_config_to_yaml": (lambda manager: manager.save_config_to_yaml(), ("custom", "keep"), 1),
    "update_llm_model": (
        _YAML_WRITERS["update_llm_model"],
        ("backend", "llm", "local", "providers", "ollama", "selected_model"),
        "new",
    ),
    "save_full_config": (_YAML_WRITERS["save_full_config"], ("ui", "theme"), "new"),
    "save_full_config-read": (
        lambda manager: _Service.save_full_config({**_Service.get_full_config(), "ui": {"theme": "new"}}),
        ("ui", "theme"),
        "new",
    ),
    "update_backend_settings": (_YAML_WRITERS["update_backend_settings"], ("backend", "timeout"), 5),
    "update_redis_config": (_YAML_WRITERS["update_redis_config"], ("task_transport", "type"), "local"),
    "set_config_value_async": (
        lambda manager: asyncio.run(manager.set_config_value_async("main", "ui.theme", "new")),
        ("ui", "theme"),
        "new",
    ),
}


@pytest.mark.parametrize("write,path,value", _AFTER_A_FAILED_LOAD.values(), ids=_AFTER_A_FAILED_LOAD.keys())
def test_a_repaired_file_is_loaded_before_it_is_written(manager, tmp_path, write, path, value):
    """The user's values survive and the change is saved, although memory was built without the file."""
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)

    write(manager)

    saved = _on_disk(tmp_path / "config.yaml")
    assert saved["custom"] == {"keep": 1}
    assert saved["chat"]["max_messages"] == 7
    for key in path:
        saved = saved[key]
    assert saved == value


def test_the_async_setter_loads_a_repaired_settings_file_and_builds_on_it(manager, tmp_path):
    """No sync read is needed first, and the redacted Redis copy is not what gets written."""
    target = tmp_path / "settings.json"
    target.write_text(_BROKEN_JSON["syntax"], encoding="utf-8")
    manager.reload()
    target.write_text(json.dumps(_USER_FILE), encoding="utf-8")
    manager._load_from_redis_cache = AsyncMock(return_value={"custom": {"keep": "[REDACTED]"}})

    with pytest.raises(ConfigFileUnloadableError, match="repaired"):  # built before the repair was loaded
        asyncio.run(manager.save_config_async("settings", {"ui": {"theme": "new"}}))
    assert _on_disk(target) == _USER_FILE

    asyncio.run(manager.set_config_value_async("settings", "ui.theme", "new"))
    assert _on_disk(target) == {**_USER_FILE, "ui": {"theme": "new"}}

    target.write_text(_BROKEN_JSON["syntax"], encoding="utf-8")  # broken again, after a good load
    with pytest.raises(ConfigFileUnloadableError, match="settings.json"):
        asyncio.run(manager.set_config_value_async("settings", "ui.theme", "other"))
    assert target.read_text(encoding="utf-8") == _BROKEN_JSON["syntax"]


def test_a_read_after_the_repair_is_not_the_defaults(manager, tmp_path):
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)

    assert _Service.get_backend_settings()["timeout"] == 7


def test_a_value_set_before_the_repair_was_loaded_is_refused_not_dropped(manager, tmp_path):
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)
    manager.set_nested("ui.theme", "new")

    with pytest.raises(ConfigFileUnloadableError, match="repaired"):
        manager.save_config_to_yaml()
    assert _on_disk(tmp_path / "config.yaml") == _USER_FILE

    manager.get("ui")  # the next read loads the file
    manager.set_nested("ui.theme", "new")
    manager.save_config_to_yaml()
    assert _on_disk(tmp_path / "config.yaml")["custom"] == {"keep": 1}


@pytest.mark.parametrize("a_load_raises", [False, True])
def test_content_built_before_the_repair_was_loaded_is_not_written_by_the_async_save(manager, tmp_path, a_load_raises):
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)
    if a_load_raises:
        _then_a_load_that_raises(manager, tmp_path)
        (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    built_from_defaults = manager.to_dict()

    with pytest.raises(ConfigFileUnloadableError, match="repaired"):
        asyncio.run(manager.save_config_async("main", built_from_defaults))
    assert _on_disk(tmp_path / "config.yaml") == _USER_FILE

    asyncio.run(manager.save_config_async("main", manager.to_dict()))
    assert _on_disk(tmp_path / "config.yaml")["custom"] == {"keep": 1}


def _redis_edit_refused_at_the_write(manager):
    """The refusal comes after the edit was made, as when the file breaks under it."""
    with patch.object(_Service, "_save_config_to_file", _refuse):
        _Service.update_redis_config({"host": "new"})


def _then_a_load_that_raises(manager, tmp_path):
    """A later load fails on settings.json: it drops the YAML failure from the record and adopts nothing."""
    (tmp_path / "settings.json").write_text(_BROKEN_JSON["not-a-mapping"], encoding="utf-8")
    with pytest.raises(ValueError):
        manager.reload()


@pytest.mark.parametrize("write,path,value", _AFTER_A_FAILED_LOAD.values(), ids=_AFTER_A_FAILED_LOAD.keys())
def test_a_load_that_raises_does_not_hide_that_memory_missed_the_file(manager, tmp_path, write, path, value):
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)
    _then_a_load_that_raises(manager, tmp_path)
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")  # both files are repaired now

    write(manager)

    saved = _on_disk(tmp_path / "config.yaml")
    assert saved["custom"] == {"keep": 1}
    for key in path:
        saved = saved[key]
    assert saved == value


@pytest.mark.parametrize("name", ["save_config_to_yaml", "update_llm_model", "save_full_config", "update_redis_config"])
def test_a_settings_file_still_broken_is_refused_by_its_name_only(manager, tmp_path, name):
    write = _AFTER_A_FAILED_LOAD[name][0]
    _load_broken_then_repair(manager, tmp_path, _USER_FILE)
    _then_a_load_that_raises(manager, tmp_path)

    with pytest.raises(ConfigFileUnloadableError) as refusal:
        write(manager)

    assert str(refusal.value).startswith("settings.json ")
    assert str(tmp_path) not in str(refusal.value)
    assert _on_disk(tmp_path / "config.yaml") == _USER_FILE


_NESTED_EDITS = {
    "update_redis_config": _redis_edit_refused_at_the_write,
    "set_config_value_async": lambda manager: asyncio.run(
        manager.set_config_value_async("main", "task_transport.redis.host", "new")
    ),
}


@pytest.mark.parametrize("write", _NESTED_EDITS.values(), ids=_NESTED_EDITS.keys())
def test_a_refused_edit_stays_out_of_the_live_config_and_later_saves(manager, tmp_path, write):
    good = json.dumps({"task_transport": {"redis": {"host": "old"}}})
    (tmp_path / "config.yaml").write_text(good, encoding="utf-8")
    manager.reload()
    (tmp_path / "config.yaml").write_text(_BROKEN_YAML["syntax"], encoding="utf-8")

    with pytest.raises(ConfigFileUnloadableError):
        write(manager)
    assert manager.get_nested_loaded("task_transport.redis.host") == "old"

    manager.set_nested("ui.theme", "other")
    with pytest.raises(
        ConfigFileUnloadableError, match=r"config\.yaml"
    ):  # a lost credential could not be told (#23908)
        manager.save_settings()
    assert _on_disk(tmp_path / "settings.json") == {}

    (tmp_path / "config.yaml").write_text(good, encoding="utf-8")
    manager.set_nested("ui.theme", "other")
    manager.save_settings()
    assert _on_disk(tmp_path / "settings.json")["ui"]["theme"] == "other"
    assert "task_transport" not in _on_disk(tmp_path / "settings.json")


@pytest.mark.parametrize("file_name,write", _KEEPING_WRITERS)
def test_no_key_is_lost_by_saving_after_a_repair(manager, tmp_path, file_name, write):
    target = tmp_path / file_name
    target.write_text("{not: [valid", encoding="utf-8")
    manager.reload()  # this process loads the broken file, so memory is built without it
    with pytest.raises(ConfigFileUnloadableError):
        write(manager)

    target.write_text(_REPAIRED, encoding="utf-8")
    write(manager)

    assert _on_disk(target)["custom"] == {"keep": 1}


_MODEL = "backend.llm.local.providers.ollama.selected_model"


@pytest.mark.parametrize("settings", ['{"ui": {"theme": "kept"}}', None], ids=["settings-file", "no-settings-file"])
@pytest.mark.parametrize("restore_fails", [False, True])
def test_a_model_change_whose_yaml_write_fails_changes_neither_file(manager, tmp_path, settings, restore_fails):
    target = tmp_path / "settings.json"
    target.unlink()
    if settings is not None:
        target.write_text(settings, encoding="utf-8")
    manager.reload()
    before_yaml = (tmp_path / "config.yaml").read_bytes()
    before_model = manager.get_nested(_MODEL)
    real_write = sync_ops.write_atomically

    def fail(path, content):
        if path == manager.base_config_file:
            raise OSError("disk full")
        if restore_fails:
            raise OSError("restore failed")
        real_write(path, content)

    with patch.object(sync_ops, "write_atomically", fail), pytest.raises(OSError, match="disk full"):
        if restore_fails and settings is None:
            with patch.object(type(target), "unlink", side_effect=OSError("restore failed")):
                manager.update_llm_model("new")
        else:
            manager.update_llm_model("new")

    assert (tmp_path / "config.yaml").read_bytes() == before_yaml
    if not restore_fails:
        assert (target.read_text(encoding="utf-8") if target.exists() else None) == settings
        assert manager.get_nested(_MODEL) == before_model


def test_a_model_change_refused_over_a_broken_settings_file_does_not_touch_it(manager, tmp_path):
    target = tmp_path / "settings.json"
    target.write_text("{ broken", encoding="utf-8")
    before = target.stat()

    with pytest.raises(ConfigFileUnloadableError):
        manager.update_llm_model("new")

    after = target.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_reload_while_the_cache_is_built_makes_the_next_read_rebuild_it(manager, tmp_path):
    read = manager.to_dict

    def read_then_reload():
        content = read()
        (tmp_path / "config.yaml").write_text(json.dumps({"ui": {"theme": "reloaded"}}), encoding="utf-8")
        manager.reload()
        return content

    with patch.object(manager, "to_dict", read_then_reload):
        _Service.get_full_config()

    assert _Service.get_full_config()["ui"]["theme"] == "reloaded"


def test_a_cache_built_while_the_manager_was_stale_serves_the_next_read(manager):
    manager._sync_cache_timestamp = None  # as after its cache time: the build itself loads the files again

    built = _Service.get_full_config()

    assert _Service.get_full_config() is built


def test_a_cache_built_from_the_defaults_is_not_saved_over_a_repaired_file(manager, tmp_path):
    """A read cached the defaults, the file was repaired, and another reader loaded it."""
    (tmp_path / "config.yaml").write_text(_BROKEN_YAML["syntax"], encoding="utf-8")
    manager.reload()
    assert _Service.get_full_config()["ui"]["theme"] != "mine"
    (tmp_path / "config.yaml").write_text(json.dumps({"ui": {"theme": "mine"}}), encoding="utf-8")
    manager.reload()

    _Service.save_full_config(_Service.get_full_config())

    assert _on_disk(tmp_path / "config.yaml")["ui"]["theme"] == "mine"


def test_a_file_that_stays_broken_is_checked_once_until_it_changes(manager, tmp_path):
    (tmp_path / "config.yaml").write_text(_BROKEN_YAML["syntax"], encoding="utf-8")
    manager.reload()

    with patch.object(sync_ops, "require_loadable", wraps=sync_ops.require_loadable) as check:
        for _ in range(3):
            _Service.get_backend_settings()
            _Service.get_full_config()
        assert check.call_count == 1

        (tmp_path / "config.yaml").write_text(json.dumps(_USER_FILE), encoding="utf-8")
        assert _Service.get_backend_settings()["timeout"] == 7


@pytest.mark.parametrize("content", _BROKEN_JSON.values(), ids=_BROKEN_JSON.keys())
@pytest.mark.parametrize("name", ["save_full_config", "update_backend_settings", "update_redis_config"])
def test_a_broken_settings_file_refuses_the_save_before_the_yaml_is_written(manager, tmp_path, name, content):
    (tmp_path / "settings.json").write_text(content, encoding="utf-8")
    before = (tmp_path / "config.yaml").read_bytes()

    with pytest.raises(ConfigFileUnloadableError) as refusal:
        _YAML_WRITERS[name](manager)

    assert str(refusal.value).startswith("settings.json ")
    assert (tmp_path / "config.yaml").read_bytes() == before


def test_reading_the_embedding_settings_does_not_change_what_a_later_save_writes(manager, tmp_path):
    from api import embeddings

    section = {"provider": "ollama", "providers": {"ollama": {"selected_model": "stored"}}}
    (tmp_path / "config.yaml").write_text(
        json.dumps({"backend": {"llm": {"unified": {"embedding": section}}}}), encoding="utf-8"
    )
    manager.reload()

    with (
        patch.object(embeddings, "config_manager", manager),
        patch.object(embeddings, "active_embedding_model", lambda: "in-use"),
    ):
        response = asyncio.run(embeddings.get_embedding_settings(current_user={}))
    manager.set_nested("ui.theme", "other")
    manager.save_config_to_yaml()

    assert b"in-use" in response.body
    saved = _on_disk(tmp_path / "config.yaml")["backend"]["llm"]["unified"]["embedding"]
    assert saved["providers"]["ollama"]["selected_model"] == "stored"


def test_the_response_names_the_file_to_repair(manager, tmp_path):
    app = FastAPI()
    register_config_file_handlers(app)

    @app.post("/save")
    @with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="save", error_code_prefix="TEST")
    async def save():
        manager.save_config_to_yaml()
        return {"status": "success"}

    (tmp_path / "config.yaml").write_text(_BROKEN_YAML["syntax"], encoding="utf-8")
    response = TestClient(app, raise_server_exceptions=False).post("/save")

    assert response.status_code == 500
    assert response.json() == {
        "detail": "config.yaml cannot be loaded, so it was not changed. Repair the file, then save again."
    }


def test_the_application_registers_the_handler():
    from app_factory import _register_exception_handlers

    app = FastAPI()
    _register_exception_handlers(app)

    assert ConfigFileUnloadableError in app.exception_handlers


# Routes that turn every failure into their own message must let this one through.


def _refuse(*_args, **_kwargs):
    raise ConfigFileUnloadableError(SimpleNamespace(name="config.yaml"))


def _redis_route():
    from api import redis as redis_api

    with patch.object(redis_api.ConfigService, "update_redis_config", _refuse):
        asyncio.run(redis_api.update_redis_config({}))


def _settings_route():
    from api import settings_config

    settings_config._guarded_save(SimpleNamespace(headers={}), "settings", dict, _refuse, {})


def _rollback_route():
    from api import config_revisions

    with patch.object(config_revisions, "ConfigRevisionService") as service:
        service.return_value.get_revision = AsyncMock(return_value=None)
        service.return_value.rollback_to_revision = AsyncMock(side_effect=_refuse)
        asyncio.run(
            config_revisions.rollback_to_revision("system", "settings", uuid.uuid4(), actor="admin", session=None)
        )


def _web_research_save_route():
    from api import web_research_settings as web_api

    with patch.object(web_api, "_persist", _refuse):
        asyncio.run(web_api.update_research_settings(None, web_api.WebResearchSettingsUpdate(), True))


def _web_research_switch_route():
    from api import web_research_settings as web_api

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_researcher=object())))
    with patch.object(web_api, "_persist", _refuse):
        asyncio.run(web_api._set_enabled(request, True))


def _embeddings_route():
    from api import embeddings

    with patch.object(embeddings, "set_nested_and_save", _refuse):
        asyncio.run(embeddings.refresh_embedding_models("ollama", admin_check=True))


def _optimization_route():
    from api import llm_optimization

    with patch.object(llm_optimization, "merge_nested_and_save", _refuse):
        settings = llm_optimization.InferenceOptimizationSettings()
        asyncio.run(llm_optimization.update_inference_optimization_settings(settings, admin_check=True))


def _speech_provider_route():
    from api import speech_setup
    from voice_processing.providers import selection

    with patch.object(selection, "set_recognition_choice", _refuse):
        asyncio.run(speech_setup.choose_speech_recognition(speech_setup.SpeechChoice(choice=None), None))


@pytest.mark.parametrize(
    "call",
    [
        _redis_route,
        _settings_route,
        _rollback_route,
        _web_research_save_route,
        _web_research_switch_route,
        _embeddings_route,
        _optimization_route,
        _speech_provider_route,
    ],
)
def test_a_route_does_not_replace_the_refusal_with_its_own_error(call):
    with pytest.raises(ConfigFileUnloadableError):
        call()
