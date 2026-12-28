# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: the speech provider choice is read from one place, which no general settings write reaches."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import config
from api import settings_config
from api.settings import router
from api.user_management.dependencies import get_db_session
from autobot_shared.ssot_hf_models import SPEECH_CHOICE_FILE
from config.manager import ConfigManager
from config.settings_merge import merge_into_settings_file
from services.config_service import ConfigService
from voice_processing.providers import selection

_BACKEND = Path(__file__).resolve().parents[2]
_KEYS = {"transcriber": {"asr_provider": "deepgram"}}
_CHANGERS = {"set_recognition_choice", "set_active_asr_provider", "_store", "write_choice_file"}
_WRITES = {"post", "put", "patch", "delete", "api_route"}


@pytest.fixture()
def chosen(tmp_path, monkeypatch):
    """This server is chosen, in a choice file of its own."""
    monkeypatch.setattr(selection, "_choice_path", lambda: tmp_path / "speech_recognition.json")
    selection.set_recognition_choice("local")


@pytest.fixture()
def general(tmp_path, monkeypatch):
    """A real config manager over a temporary directory."""
    manager = ConfigManager(config_dir=str(tmp_path))
    monkeypatch.setattr(config, "config_manager", manager, raising=False)
    ConfigService.clear_cache()
    yield manager
    ConfigService.clear_cache()  # what was read from the temporary files must not outlive the test


def _set_and_save(manager):
    manager.set_nested("transcriber.asr_provider", "deepgram")
    manager.save_settings()


def _yaml_save(manager):
    manager.set_nested("transcriber.asr_provider", "deepgram")
    manager.save_config_to_yaml()


def _merge_save(manager):
    merge_into_settings_file(manager.settings_file, _KEYS)


@pytest.mark.parametrize("write", [_set_and_save, _yaml_save, _merge_save])
def test_a_general_writer_does_not_change_the_choice(chosen, general, write):
    write(general)

    assert selection.recognition_choice() == "local"


@pytest.mark.parametrize(
    "route",
    [r for r in settings_config.router.routes if isinstance(r, APIRoute) and r.methods == {"POST"}],
    ids=lambda r: r.path,
)
def test_no_general_settings_route_changes_the_choice(chosen, general, monkeypatch, route):
    import services.config_merge as config_merge_module
    import services.config_service as config_service_module

    monkeypatch.setattr(config_service_module, "config_manager", general)
    monkeypatch.setattr(config_merge_module, "config_manager", general)
    revisions = MagicMock(return_value=MagicMock(create_revision=AsyncMock()))
    monkeypatch.setattr(settings_config, "ConfigRevisionService", revisions)
    app = FastAPI()
    app.include_router(router, prefix="/api/settings")
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    app.dependency_overrides[settings_config.require_settings_admin] = lambda: "admin-user"

    answer = TestClient(app).post(f"/api/settings{route.path}", json=_KEYS)

    assert answer.status_code == 200, answer.text
    if route.path != "/clear-cache":  # the control: the general settings did take the key
        assert "asr_provider" in general.base_config_file.read_text(encoding="utf-8")
    assert selection.recognition_choice() == "local"


def _sources():
    for path in _BACKEND.rglob("*.py"):
        parts = path.relative_to(_BACKEND).parts
        if not ({"tests", "testkit", "venv", "node_modules"} & set(parts)) and "_test" not in path.stem:
            if not path.name.startswith("test_"):
                yield path, path.read_text(encoding="utf-8", errors="replace")


def test_only_the_speech_setup_route_changes_the_choice():
    """Every route that is not a read, in every module: one of them reaches the writers, the SLM page's."""
    reaching = set()
    for path, text in _sources():
        if path.name == "selection.py" or not any(name in text for name in _CHANGERS):
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            routed = any(
                isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in _WRITES
                for d in node.decorator_list
            )
            used = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            used |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            if routed and used & _CHANGERS:
                reaching.add((path.name, node.name))

    assert reaching == {("speech_setup.py", "choose_speech_recognition")}


def test_only_the_selection_module_writes_under_the_choice_file_s_name():
    named = {path.name for path, text in _sources() if SPEECH_CHOICE_FILE in text or "SPEECH_CHOICE_FILE" in text}

    assert named == {"selection.py"}  # the pre-fetch in autobot_shared reads it, and is outside this tree


def _earlier(tmp_path, monkeypatch, settings=None, hand=None):
    manager = SimpleNamespace(
        config_dir=tmp_path, settings_file=tmp_path / "settings.json", base_config_file=tmp_path / "config.yaml"
    )
    if settings is not None:
        manager.settings_file.write_text(settings, encoding="utf-8")
    if hand is not None:
        manager.base_config_file.write_text(f"transcriber:\n  asr_provider: {hand}\n", encoding="utf-8")
    monkeypatch.setattr(config, "config_manager", manager, raising=False)
    monkeypatch.setattr(selection, "_take_over_failed", False)
    monkeypatch.delenv("TRANSCRIBER_ASR_PROVIDER", raising=False)
    return manager


def test_a_choice_written_by_hand_is_taken_over_once(tmp_path, monkeypatch):
    manager = _earlier(tmp_path, monkeypatch, hand="google")

    selection.take_over_earlier_choice()
    manager.base_config_file.write_text("transcriber:\n  asr_provider: deepgram\n", encoding="utf-8")
    selection.take_over_earlier_choice()

    assert selection.recognition_choice() == "google"


def test_a_later_write_to_the_general_settings_is_not_taken_over(tmp_path, monkeypatch):
    manager = _earlier(tmp_path, monkeypatch)

    selection.take_over_earlier_choice()
    manager.settings_file.write_text(json.dumps(_KEYS), encoding="utf-8")
    selection.take_over_earlier_choice()

    assert selection.recognition_choice() is None


def test_settings_that_cannot_be_read_choose_nothing_and_are_tried_again(tmp_path, monkeypatch):
    manager = _earlier(tmp_path, monkeypatch, settings="{not json")
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "deepgram")

    assert selection.recognition_choice() is None
    assert not (tmp_path / "speech_recognition.json").exists()

    manager.settings_file.write_text(json.dumps({"transcriber": {"asr_provider": "none"}}), encoding="utf-8")
    assert selection.recognition_choice() == "local"


def test_a_missing_choice_file_is_not_taken_over_a_second_time(tmp_path, monkeypatch):
    _earlier(tmp_path, monkeypatch)
    selection.take_over_earlier_choice()
    (tmp_path / "speech_recognition.json").unlink()
    (tmp_path / "settings.json").write_text('{"transcriber": {"asr_provider": "google"}}', encoding="utf-8")
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "deepgram")
    selection.take_over_earlier_choice()
    assert selection.recognition_choice() is None


@pytest.mark.parametrize("content", ["{}", '{"asr_provider": ""}', '{"asr_provider": 1}', "[]"])
def test_a_choice_file_without_a_choice_in_it_reads_as_damaged(tmp_path, monkeypatch, content):
    _earlier(tmp_path, monkeypatch)
    (tmp_path / "speech_recognition.json").write_text(content, encoding="utf-8")
    monkeypatch.setenv("TRANSCRIBER_ASR_PROVIDER", "deepgram")
    assert selection.recognition_choice() is None


def test_only_two_modules_name_the_choice_file_writer():
    sources = list(_sources())
    named = {path.relative_to(_BACKEND).as_posix() for path, text in sources if "write_choice_file" in text}

    assert sources
    assert named == {"voice_processing/saved_choice.py", "voice_processing/providers/selection.py"}


def test_an_earlier_value_that_is_not_text_takes_nothing_over(tmp_path, monkeypatch):
    _earlier(tmp_path, monkeypatch, settings=json.dumps({"transcriber": {"asr_provider": 7}}))
    log = MagicMock()
    monkeypatch.setattr(selection, "logger", log)

    selection.take_over_earlier_choice()

    assert selection.recognition_choice() is None
    assert selection.recognition_choice() is None
    assert not (tmp_path / "speech_recognition.json").exists()
    log.error.assert_called_once()


def test_an_empty_earlier_value_is_stored_as_nothing_chosen(tmp_path, monkeypatch):
    _earlier(tmp_path, monkeypatch, settings=json.dumps({"transcriber": {"asr_provider": ""}}))

    selection.take_over_earlier_choice()

    saved = json.loads((tmp_path / "speech_recognition.json").read_text(encoding="utf-8"))
    assert saved == {"asr_provider": None}


def test_an_earlier_value_does_not_return_after_a_save_whose_data_record_failed(tmp_path, monkeypatch):
    _earlier(tmp_path, monkeypatch, settings=json.dumps(_KEYS))
    (tmp_path / "a-file").write_text("", encoding="utf-8")
    monkeypatch.setattr(selection, "_record_path", lambda: tmp_path / "a-file" / "record")  # cannot be made
    selection.set_recognition_choice("local")
    (tmp_path / "speech_recognition.json").unlink()

    selection.take_over_earlier_choice()

    assert selection.recognition_choice() is None
