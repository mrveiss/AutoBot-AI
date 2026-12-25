# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A ``config_manager`` imported while the manager is being built works once it is built (#23781).

The build cases run in a fresh interpreter with a time limit: this process already has a manager,
and a hang must not stop the suite.
"""

from __future__ import annotations

import asyncio
import inspect
import subprocess
import sys
from unittest.mock import patch

import pytest
from repo_tests._paths import repo_root

import config
from autobot_shared.logging_manager import LoggingManager
from config import manager_stub
from config.manager import ConfigManager

_ROOT = repo_root()

_HEADER = """
import asyncio, sys
sys.path[:0] = [{root!r} + "/autobot-backend", {root!r}]
import config
import config.manager
from config.manager import ConfigManager, get_config_manager
real_init, kept = ConfigManager.__init__, []
assert get_config_manager.peek() is None, "built before the probe could watch the build"
"""

_KEPT = """
def refused(write):
    try:
        write()
    except config.ConfigNotReadyError:
        return True
    return False

def init(self, *args, **kwargs):
    from config import config_manager as stub
    kept.append((stub, stub.get_nested))
    assert stub.get_nested("probe.value", "default") == "default"
    assert refused(lambda: stub.set_nested("probe.value", 1))
    assert refused(lambda: stub.set("probe", 1))
    assert refused(lambda: setattr(stub, "probe", 1))
    assert refused(lambda: asyncio.run(stub.save_config_async("main", {{}})))
    assert refused(lambda: asyncio.run(stub.set_config_value_async("main", "a", 1)))
    real_init(self, *args, **kwargs)

ConfigManager.__init__ = init
manager = {build}
stub, bound_read = kept[0]
assert stub is not manager and isinstance(stub, ConfigManager)
stub.set_nested("probe.value", 7)
assert manager.get_nested("probe.value") == 7
manager.set_nested("probe.other", 8)
assert stub.get_nested("probe.other") == bound_read("probe.other") == 8
stub.probe_attribute = 9
assert manager.probe_attribute == 9
print("OK")
"""

_FAILED_BUILD = """
def failing(self, *args, **kwargs):
    from config import config_manager as stub
    kept.append(stub)
    raise ValueError("first build fails")

ConfigManager.__init__ = failing
try:
    config.config_manager
except ValueError:
    pass
else:
    raise AssertionError("the first build did not fail")
ConfigManager.__init__ = real_init
manager = config.config_manager
kept[0].set_nested("probe.value", 3)
assert manager.get_nested("probe.value") == 3
print("OK")
"""

_LOGGER = """
import logging, os
real_load, made = config.manager.load_configuration, []

def load(*args, **kwargs):
    data = real_load(*args, **kwargs)
    data.setdefault("logging", {{}}).update(
        log_level="DEBUG", format="CONFIGURED %(message)s", file_handlers={{"backend": {log!r}}}
    )
    if not made:
        from autobot_shared.logging_manager import get_logger, setup_logging
        setup_logging()
        made.append(get_logger("made.during.build"))
        assert made[0].level == logging.INFO, "it did not read the stand-in's default"
    return data

config.manager.load_configuration = load
{build}
assert made, "the patched load never ran"
assert made[0].level == logging.DEBUG, made[0].level
made[0].debug("hello")
for handler in made[0].handlers:
    handler.flush()
    assert handler.formatter._fmt == "CONFIGURED %(message)s", handler
with open({log!r}, encoding="utf-8") as written:
    assert "CONFIGURED hello" in written.read()
print("OK")
"""


def _run(body: str, **values) -> None:
    source = (_HEADER + body).format(root=str(_ROOT), **values)
    done = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True, timeout=180, cwd=_ROOT)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "OK" in done.stdout


@pytest.mark.parametrize("build", ["config.config_manager", "get_config_manager()"], ids=["by-name", "direct"])
def test_a_name_imported_during_the_build_reads_and_writes_the_manager(build: str) -> None:
    _run(_KEPT, build=build)


def test_a_name_kept_from_a_failed_build_works_after_a_later_one() -> None:
    _run(_FAILED_BUILD)


_TRIGGERS = {
    "by-name": "config.config_manager",
    "direct": "get_config_manager()",
    "direct-then-get-logger": (
        "get_config_manager()\nfrom autobot_shared.logging_manager import get_logger\nget_logger('after.build')"
    ),
}


@pytest.mark.parametrize("build", _TRIGGERS.values(), ids=_TRIGGERS.keys())
def test_a_logger_made_during_the_build_gets_the_configured_settings(build: str, tmp_path) -> None:
    _run(_LOGGER, build=build, log=str(tmp_path / "configured.log"))


_REENTRY = """
def init(self, *args, **kwargs):
    kept.append(get_config_manager())
    try:
        get_config_manager(config_dir="other")
    except RuntimeError:
        kept.append("refused")
    real_init(self, *args, **kwargs)

ConfigManager.__init__ = init
manager = get_config_manager()
again, refused = kept
assert refused == "refused" and type(again) is config._ConfigStub
again.probe_attribute = 4
assert manager.probe_attribute == 4
assert get_config_manager() is manager and config.get_config_manager is get_config_manager
print("OK")
"""


def test_the_building_thread_can_ask_for_the_manager_again() -> None:
    _run(_REENTRY)


def test_asking_for_a_built_manager_runs_a_repair_that_had_to_wait(monkeypatch) -> None:
    assert config.config_manager is config.get_config_manager.peek(), "no built manager"
    answers = iter([False, True])  # the logging lock is busy, then free
    monkeypatch.setattr(LoggingManager, "reapply_configuration", lambda: next(answers))
    monkeypatch.setattr(manager_stub, "defaults_used_for_logging", True)
    config.get_config_manager()
    assert manager_stub.defaults_used_for_logging
    config.get_config_manager()
    assert not manager_stub.defaults_used_for_logging


def test_a_stand_in_is_never_taken_for_the_manager(monkeypatch) -> None:
    assert config.config_manager is config.get_config_manager.peek(), "no built manager to fall back to"
    monkeypatch.setitem(config._lazy_cache, "config_manager", config._ConfigStub())
    assert manager_stub._real_manager() is config.get_config_manager.peek()


@pytest.fixture
def no_manager(monkeypatch):
    monkeypatch.setattr(manager_stub, "_real_manager", lambda: None)


@pytest.mark.parametrize("name", sorted(manager_stub._ANSWERS))
def test_each_answer_takes_what_the_managers_method_takes(name: str, no_manager) -> None:
    real = inspect.signature(getattr(ConfigManager, name)).parameters.values()
    answer = getattr(config._ConfigStub(), name)
    assert [(p.name, p.default) for p in inspect.signature(answer).parameters.values()] == [
        (p.name, p.default) for p in real if p.name != "self"
    ]
    assert inspect.iscoroutinefunction(answer) == inspect.iscoroutinefunction(getattr(ConfigManager, name))


def test_before_a_manager_reads_answer_defaults_and_the_stand_in_is_truthy(no_manager) -> None:
    stub = config._ConfigStub()
    assert stub
    assert not isinstance(stub, ConfigManager)
    assert stub.get("a", 1) == 1
    default = {"a": []}
    copied = stub.get_nested_copy("a", default)
    assert copied == default and copied["a"] is not default["a"]
    assert asyncio.run(stub.load_config_async("settings", use_cache=False)) == {}
    assert asyncio.run(stub.get_config_value_async("main", "a", 2)) == 2
    with pytest.raises(AttributeError, match="not built yet"):
        stub.update_llm_model("model")


def test_patching_through_the_stand_in_patches_the_manager_and_is_undone(monkeypatch) -> None:
    manager = config.config_manager
    monkeypatch.setattr(manager_stub, "_real_manager", lambda: manager)
    stub = config._ConfigStub()
    with patch.object(stub, "get_nested", return_value="patched"):
        assert manager.get_nested("a") == "patched"
    assert "get_nested" not in vars(manager)
