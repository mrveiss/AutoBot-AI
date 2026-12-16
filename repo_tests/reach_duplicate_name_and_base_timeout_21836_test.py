# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A reach name is declared once, and a hung base command is a typed error (#21836, #21838).

``declare()`` used to end with ``REGISTRY[name] = reach``, so two modules declaring one name left the floor to
whichever imported last. The base-side subprocess paths raised a raw ``TimeoutExpired`` where ``_git`` converts it.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest
from repo_tests import _reach, _reach_base
from repo_tests._ratchet_base import BaseUnavailable
from repo_tests._reach import Reach

# `self-check::`: the coverage sweep (reach_declarations_test) git-greps every literal declare() name and skips
# test-local ones by this prefix. Keep the name a literal in _CALL so that grep reads it.
_NAME = "self-check::same-name"
_CALL = 'declare("self-check::same-name", discover=lambda root: [], what="things", floor=5, growth=1)'


def _declare_from(module: str, filename: str) -> None:
    """Run one ``declare`` call as though it sat in *module*, which lives in *filename*."""
    exec(_CALL, {"__name__": module, "__file__": filename, "declare": _reach.declare})  # noqa: S102


@pytest.fixture
def registry(monkeypatch) -> dict:
    fresh: dict = {}
    monkeypatch.setattr(_reach, "REGISTRY", fresh)
    return fresh


def test_a_second_declaration_of_a_name_from_another_module_fails(registry) -> None:
    _declare_from("guard_one", "/guards/one.py")
    with pytest.raises(ValueError) as caught:
        _declare_from("guard_two", "/guards/two.py")
    assert _NAME in str(caught.value) and "guard_one" in str(caught.value) and "guard_two" in str(caught.value)
    assert registry[_NAME].module == "guard_one", "the first declaration must stay in place"


def test_one_module_declaring_its_name_again_is_not_a_collision(registry) -> None:
    _declare_from("guard_one", "/guards/one.py")
    _declare_from("guard_one", "/guards/one.py")
    assert list(registry) == [_NAME]


def test_the_same_file_imported_under_two_module_names_is_one_declaration(registry, monkeypatch) -> None:
    held = types.ModuleType("guard_one")
    held.__file__ = "/guards/one.py"
    monkeypatch.setitem(sys.modules, "guard_one", held)
    _declare_from("guard_one", "/guards/one.py")
    _declare_from("repo_tests.guard_one", "/guards/one.py")
    assert registry[_NAME].module == "repo_tests.guard_one"


def _hung(*_args, **kwargs):
    raise subprocess.TimeoutExpired("git", kwargs.get("timeout", 0))


def test_a_timed_out_base_measurement_raises_base_unavailable(monkeypatch, tmp_path) -> None:
    reach = Reach(name="slow", discover=lambda _r: [], pinned_floor=1, what="things", module="guard_one")
    monkeypatch.setattr(_reach_base, "base_tree", lambda: tmp_path)
    monkeypatch.setattr(_reach_base, "_declaring_file", lambda _r: "guard_one.py")
    monkeypatch.setattr(_reach_base.subprocess, "run", _hung)
    with pytest.raises(BaseUnavailable) as caught:
        _reach_base._measure_at_base([reach])
    assert "the base measurement" in str(caught.value) and str(_reach_base._MEASURE_TIMEOUT_S) in str(caught.value)


def test_a_timed_out_git_call_still_raises_base_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(_reach_base.subprocess, "run", _hung)
    with pytest.raises(BaseUnavailable, match="git rev-parse timed out after 600 s"):
        _reach_base._git("rev-parse", "HEAD")


def test_a_hung_git_archive_raises_base_unavailable(monkeypatch, tmp_path: Path) -> None:
    real = subprocess.Popen
    monkeypatch.setattr(_reach_base.subprocess, "Popen", lambda _cmd, **kw: real(["sleep", "30"], **kw))
    monkeypatch.setattr(_reach_base, "_ARCHIVE_TIMEOUT_S", 0.2)
    with pytest.raises(BaseUnavailable, match="git archive .* timed out after 0.2 s"):
        _reach_base._extract("base-commit", tmp_path)
