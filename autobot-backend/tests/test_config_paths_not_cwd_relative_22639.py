# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22639: a config file is found wherever the process was started.

Each test starts in a folder holding a decoy ``config/`` file, which is what a
start-folder-relative default would read.
"""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import voice_interface
from autobot_shared.npu.integration import NPU_WORKERS_CONFIG, NPUWorkerPool, load_worker_config
from autobot_shared.ssot_constants import PATH
from config.manager import get_config_manager
from context_window_lookup import known_context_window_tokens
from context_window_manager import CONTEXT_WINDOWS_CONFIG, ContextWindowManager, get_context_window_manager
from memory import essential_story
from services.memory import compression
from services.npu_worker_manager import NPUWorkerManager

DECOY_MODEL = "decoy-model-22639"


@pytest.fixture
def elsewhere(tmp_path, monkeypatch):
    """Start in another folder that has its own, wrong, config files."""
    decoys = {
        "npu_workers.yaml": {"npu": {"workers": [{"id": "decoy", "host": "decoy", "port": 1, "enabled": True}]}},
        "context_windows.yaml": {
            "models": {"default": {"name": DECOY_MODEL}, DECOY_MODEL: {"context_window_tokens": 7}},
        },
        "npu_pulse_canaries.yaml": {"model_families": {"decoy": {}}},
    }
    (tmp_path / "config").mkdir()
    for name, content in decoys.items():
        (tmp_path / "config" / name).write_text(yaml.safe_dump(content), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    get_context_window_manager.cache_clear()
    yield tmp_path
    get_context_window_manager.cache_clear()


def test_npu_pool_and_manager_share_one_registry_file(elsewhere):
    assert NPU_WORKERS_CONFIG == PATH.BACKEND_DIR / "config" / "npu_workers.yaml"
    assert NPUWorkerManager().config_file == NPU_WORKERS_CONFIG
    assert NPUWorkerPool().config_path == NPU_WORKERS_CONFIG
    assert "decoy" not in NPUWorkerPool().workers
    assert "decoy" not in [worker["id"] for worker in load_worker_config()]


def test_context_window_table_is_the_backends(elsewhere):
    table = yaml.safe_load(CONTEXT_WINDOWS_CONFIG.read_text(encoding="utf-8"))

    for manager in (ContextWindowManager(), get_context_window_manager()):
        assert manager.current_model == table["models"]["default"]["name"]
        assert DECOY_MODEL not in manager.config["models"]
    assert known_context_window_tokens(DECOY_MODEL) == 0


def test_every_context_window_reader_names_the_same_file():
    assert CONTEXT_WINDOWS_CONFIG == PATH.BACKEND_DIR / "config" / "context_windows.yaml"
    assert essential_story._YAML_PATH == CONTEXT_WINDOWS_CONFIG
    assert compression._CONFIG_PATH == CONTEXT_WINDOWS_CONFIG


def test_pulse_canaries_are_the_backends(elsewhere):
    manager = NPUWorkerManager()
    manager._load_pulse_canaries()

    canaries = PATH.BACKEND_DIR / "config" / "npu_pulse_canaries.yaml"
    assert manager._pulse_canaries == yaml.safe_load(canaries.read_text(encoding="utf-8"))["model_families"]


def test_voice_interface_reads_the_config_managers_file(elsewhere, monkeypatch):
    read = []
    monkeypatch.setattr(
        voice_interface, "load_config_file", lambda path, *_: read.append(path) or SimpleNamespace(values={})
    )

    voice_interface.VoiceInterface()

    assert read == [str(get_config_manager().base_config_file)]
    assert Path(read[0]).is_absolute()


def test_the_voice_demo_writes_no_config(elsewhere, monkeypatch):
    real = elsewhere / "config" / "config.yaml"
    real.write_text("backend: {}\n", encoding="utf-8")
    before = sorted(elsewhere.rglob("*"))
    monkeypatch.setattr("config.manager.get_config_manager", lambda: SimpleNamespace(base_config_file=real))

    runpy.run_path(voice_interface.__file__, run_name="__main__")

    assert real.read_text(encoding="utf-8") == "backend: {}\n"
    assert sorted(elsewhere.rglob("*")) == before
