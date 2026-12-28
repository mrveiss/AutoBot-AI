# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A write to settings.json changes only what was set, and nothing else in the file is lost (#18233)."""

import asyncio
import errno
import json
import stat
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from config.manager import ConfigManager
from config.settings_merge import edited_only, merge_into_settings_file
from services.config_manager_writer import merge_nested_and_save, set_nested_and_save
from voice_processing.providers import selection

_DUMMY = "dummy-value-from-the-environment"


def _write(tmp_path, content):
    (tmp_path / "settings.json").write_text(json.dumps(content), encoding="utf-8")


def _manager(tmp_path, saved):
    _write(tmp_path, saved)
    return ConfigManager(config_dir=str(tmp_path))


def _saved(tmp_path):
    return json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))


def test_a_stale_save_does_not_restore_a_choice_another_process_removed(tmp_path):
    stale = _manager(tmp_path, {"transcriber": {"asr_provider": "google"}, "ui": {"theme": "a"}})
    admin = ConfigManager(config_dir=str(tmp_path))
    admin.set_nested("transcriber.asr_provider", "none")
    admin.save_settings()

    stale.set_nested("ui.theme", "b")
    stale.save_settings()

    assert _saved(tmp_path) == {"transcriber": {"asr_provider": "none"}, "ui": {"theme": "b"}}


def test_an_explicit_set_wins_even_when_it_equals_the_stale_value(tmp_path):
    stale = _manager(tmp_path, {"transcriber": {"asr_provider": "google"}})
    _write(tmp_path, {"transcriber": {"asr_provider": "none"}})

    stale.set_nested("transcriber.asr_provider", "google")
    stale.save_settings()

    assert _saved(tmp_path)["transcriber"]["asr_provider"] == "google"


def test_a_value_changed_in_place_is_written_and_a_removed_key_is_removed(tmp_path):
    manager = _manager(tmp_path, {"a": {"list": [1], "gone": 1}})

    section = manager.get_nested("a")
    section["list"].append(2)
    del section["gone"]
    manager.save_settings()

    assert _saved(tmp_path) == {"a": {"list": [1, 2]}}


def test_an_environment_value_is_not_written_and_a_value_on_disk_stays(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_REDIS_PASSWORD", _DUMMY)
    manager = _manager(tmp_path, {"ui": {"theme": "a"}})

    manager.set_nested("transcriber.asr_provider", "none")
    manager.save_settings()
    memory = dict(manager.get_nested("memory.redis"))
    manager.set_nested("memory.redis", {**memory, "db": 3})  # a whole section set, password included
    manager.save_settings()

    assert _DUMMY not in (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert _saved(tmp_path)["memory"]["redis"] == {"db": 3}

    on_disk = {"password": _DUMMY[::-1]}  # a value an earlier save left there
    _write(tmp_path, {"memory": {"redis": on_disk}})
    manager.reload()
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _saved(tmp_path)["memory"]["redis"] == on_disk


def test_an_unreadable_file_is_left_as_it_is(tmp_path):
    manager = _manager(tmp_path, {})
    (tmp_path / "settings.json").write_text("{not json", encoding="utf-8")

    manager.set_nested("ui.theme", "b")
    with pytest.raises(ValueError):
        manager.save_settings()

    assert (tmp_path / "settings.json").read_text(encoding="utf-8") == "{not json"


def test_a_reload_cannot_land_between_a_set_and_its_save(tmp_path, monkeypatch):
    """Another thread's stale-cache reload waits until the value is on disk; one thread does not deadlock."""
    manager = _manager(tmp_path, {"transcriber": {"asr_provider": "google"}})
    set_nested = manager.set_nested
    reloads: list[threading.Thread] = []

    def set_then_let_a_reload_try(path, value):
        set_nested(path, value)
        reloads.append(threading.Thread(target=manager.reload))
        reloads[0].start()
        reloads[0].join(0.2)
        assert reloads[0].is_alive(), "the reload ran between the set and the save"

    monkeypatch.setattr(manager, "set_nested", set_then_let_a_reload_try)
    set_nested_and_save(manager, "transcriber.asr_provider", "none")
    reloads[0].join(5)

    assert _saved(tmp_path)["transcriber"]["asr_provider"] == "none"
    assert manager.get_nested("transcriber.asr_provider") == "none"


def test_the_sync_endpoint_keeps_the_saved_choice(tmp_path, monkeypatch):
    """``POST /api/settings/sync`` with the environment naming a provider: a saved "none" stays none."""
    from api import settings as settings_api

    (tmp_path / "config").mkdir()
    settings_file = tmp_path / "config" / "settings.json"
    settings_file.write_text(json.dumps({"transcriber": {"asr_provider": "none"}}), encoding="utf-8")
    manager = SimpleNamespace(
        config_dir=tmp_path / "config",
        settings_file=settings_file,
        base_config_file=tmp_path / "config" / "config.yaml",
    )
    monkeypatch.setattr("config.config_manager", manager, raising=False)
    monkeypatch.setattr("constants.path_constants.PATH", SimpleNamespace(PROJECT_ROOT=tmp_path))
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "deepgram")
    request = settings_api.ConfigSyncRequest(settings={"ui": {"theme": "b"}})

    with (
        patch.object(settings_api, "ConfigService") as service,
        patch.object(settings_api, "ConfigRevisionService") as revisions,
    ):
        service.get_full_config.return_value = {"ui": {"theme": "a"}}
        revisions.return_value.create_revision = AsyncMock()
        asyncio.run(settings_api.sync_config(request, session=None, actor="admin"))

    assert selection.recognition_choice() == "local"  # "none", taken over before or after the sync
    assert json.loads(settings_file.read_text(encoding="utf-8"))["ui"] == {"theme": "b"}


def test_a_save_that_fails_leaves_nothing_for_a_later_save_to_write(tmp_path, monkeypatch):
    manager = _manager(tmp_path, {"transcriber": {"asr_provider": "none"}})
    monkeypatch.setattr("config.config_manager", manager, raising=False)
    with patch("config.sync_ops.save_changes", side_effect=OSError("disk full")), pytest.raises(OSError):
        set_nested_and_save(manager, "transcriber.asr_provider", "google")
    assert manager.get_nested_loaded("transcriber.asr_provider") == "none"

    _write(tmp_path, {"transcriber": {"asr_provider": "deepgram"}})  # another process chose since
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _saved(tmp_path) == {"transcriber": {"asr_provider": "deepgram"}, "ui": {"theme": "b"}}


def test_a_submitted_value_equal_to_the_stale_one_is_written_and_its_siblings_are_not(tmp_path):
    stale = _manager(tmp_path, {"developer": {"enabled": True, "debug_logging": True, "more": {"a": 1, "b": 1}}})
    _write(tmp_path, {"developer": {"enabled": False, "debug_logging": False, "more": {"a": 2, "b": 2}}})

    merge_nested_and_save(stale, "developer", {"enabled": True, "more": {"a": 1, "b": 1}})

    assert _saved(tmp_path)["developer"] == {"enabled": True, "debug_logging": False, "more": {"a": 1, "b": 1}}


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _through_save(tmp_path):
    manager = ConfigManager(config_dir=str(tmp_path))
    manager.set_nested("ui.theme", "b")
    manager.save_settings()


def _through_sync(tmp_path):
    merge_into_settings_file(tmp_path / "settings.json", {"ui": {"theme": "b"}})


@pytest.mark.parametrize("write", [_through_save, _through_sync])
def test_a_new_settings_file_is_owner_only_and_an_existing_one_keeps_its_mode(tmp_path, write):
    settings_file = tmp_path / "settings.json"
    write(tmp_path)
    assert _mode(settings_file) == 0o600

    settings_file.chmod(0o640)
    write(tmp_path)
    assert _mode(settings_file) == 0o640


@pytest.mark.parametrize(
    "write",
    [
        lambda manager: merge_nested_and_save(manager, "developer", {"enabled": True}),
        lambda manager: set_nested_and_save(manager, "developer.enabled", True),
    ],
)
def test_a_writer_whose_save_fails_leaves_nothing_for_a_later_save(tmp_path, write):
    manager = _manager(tmp_path, {"developer": {"enabled": False}})
    with patch("config.sync_ops.save_changes", side_effect=OSError("disk full")), pytest.raises(OSError):
        write(manager)
    assert manager.get_nested_loaded("developer") == {"enabled": False}

    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _saved(tmp_path) == {"developer": {"enabled": False}, "ui": {"theme": "b"}}


def test_a_first_write_that_fails_leaves_no_file_and_the_next_one_works(tmp_path):
    settings_file = tmp_path / "settings.json"
    with patch("os.fdopen", side_effect=OSError(errno.ENOSPC, "disk full")), pytest.raises(OSError):
        merge_into_settings_file(settings_file, {"ui": {"theme": "a"}})
    assert not settings_file.exists()

    merge_into_settings_file(settings_file, {"ui": {"theme": "b"}})

    assert _saved(tmp_path) == {"ui": {"theme": "b"}}


def test_a_new_empty_section_is_kept_and_an_echoed_one_is_not_stored():
    """An empty section nobody had is an edit; one the view already holds changes nothing (#23716)."""
    view = {"hardware": {"order": 1}}

    assert edited_only({"new": {}, "other": {"inner": {}}}, view) == {"new": {}, "other": {"inner": {}}}
    assert edited_only({"hardware": {}}, view) == {}


def test_a_merge_creates_the_folder_of_a_missing_settings_file(tmp_path):
    target = tmp_path / "nested" / "config" / "settings.json"

    merge_into_settings_file(target, {"ui": {"theme": "b"}})

    assert json.loads(target.read_text(encoding="utf-8")) == {"ui": {"theme": "b"}}


def test_the_sync_endpoint_writes_the_file_off_the_event_loop(tmp_path, monkeypatch):
    """The merge blocks on a file lock and an fsync, so it runs on a worker thread (#3882, #23717)."""
    from api import settings as settings_api

    threads: list[threading.Thread] = []
    monkeypatch.setattr(
        "services.config_merge.merge_sync_into_settings",
        lambda *_args: threads.append(threading.current_thread()),
    )
    monkeypatch.setattr("constants.path_constants.PATH", SimpleNamespace(PROJECT_ROOT=tmp_path))
    request = settings_api.ConfigSyncRequest(settings={"ui": {"theme": "b"}})

    with (
        patch.object(settings_api, "ConfigService") as service,
        patch.object(settings_api, "ConfigRevisionService") as revisions,
    ):
        service.get_full_config.return_value = {"ui": {"theme": "a"}}
        revisions.return_value.create_revision = AsyncMock()
        asyncio.run(settings_api.sync_config(request, session=None, actor="admin"))

    assert len(threads) == 1
    assert threads[0] is not threading.main_thread()
