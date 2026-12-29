# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A created package passes outside this repository, a broken one is reported, nothing is written over (#24017)."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from autobot_shared.plugin_sdk.new_package import PackageRefused, create_package, main
from autobot_shared.plugin_sdk.package_check import check_package

_REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _forget_created_packages():
    """The packages of one test are not there for the next. ``reimporting`` would keep a newly loaded one."""
    before = set(sys.modules)
    yield
    for name in [
        name for name in set(sys.modules) - before if name.split(".")[0].startswith(("kit_", "json.", "hook"))
    ]:
        del sys.modules[name]
    sys.modules.pop("json.main", None)


def _run_its_tests(package: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "."],
        cwd=package,
        env={**os.environ, "PYTHONPATH": str(_REPOSITORY)},  # autobot_shared, and nothing of the backend
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.mark.parametrize(
    ("level", "extends"), [("module", None), ("extension", "some_module"), ("plugin", None)], ids=str
)
def test_a_created_package_passes_its_tests_from_a_directory_outside_the_repository(tmp_path, level, extends) -> None:
    package = create_package(level, f"kit_{level}", tmp_path, extends=extends)
    assert not package.resolve().is_relative_to(_REPOSITORY)

    found = _run_its_tests(package)

    assert found.returncode == 0, found.stdout + found.stderr
    assert "2 passed" in found.stdout


def _rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "old", "new", "wanted"),
    [
        (
            "kit_silent",
            "Hook.ON_TOOL_CALL.value, self.on_tool_call",
            '"on_tool_error", lambda **payload: None',
            "which is not fired",
        ),
        (
            "kit_stuck",
            "    async def shutdown",
            "    async def disable(self) -> None:\n        pass\n\n    async def shutdown",
            "did not call BasePlugin.disable()",
        ),
        (
            "kit_idle",
            "HookRegistry().register_hook(Hook.ON_TOOL_CALL.value, self.on_tool_call, plugin_name=self.manifest.name)",
            "pass",
            "registered no hook and no tool",
        ),
        (
            "kit_deaf",
            "tool_name: str, args: dict, session_id: str",
            "tool_name: str",
            "does not accept (tool_name, args, session_id)",
        ),
    ],
)
def test_a_package_that_does_not_meet_a_contract_is_reported(tmp_path, name, old, new, wanted) -> None:
    package = create_package("plugin", name, tmp_path)
    _rewrite(package / "main.py", old, new)

    problems = asyncio.run(check_package(package))

    assert any(wanted in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("name", "change", "wanted"),
    [
        ("kit_points", {"provides": {"chat.tool_prompt": {"target": "kit_points:X", "contract": "1.0"}}}, "provides"),
        ("kit_elsewhere", {"entry_point": "os.path"}, "entry_point must be 'kit_elsewhere.<module>'"),
        ("kit_newer", {"base_version": "9.0"}, "does not support"),
    ],
)
def test_a_manifest_that_could_not_load_is_refused_before_any_code_runs(tmp_path, name, change, wanted) -> None:
    package = create_package("plugin", name, tmp_path)
    manifest = json.loads((package / "plugin.json").read_text(encoding="utf-8"))
    (package / "plugin.json").write_text(json.dumps({**manifest, **change}), encoding="utf-8")
    (package / "main.py").write_text("raise AssertionError('this must not run')\n", encoding="utf-8")

    [problem] = asyncio.run(check_package(package))

    assert wanted in problem


def test_an_existing_directory_is_never_written_into(tmp_path) -> None:
    (tmp_path / "kit_taken").mkdir()
    (tmp_path / "kit_taken" / "main.py").write_text("mine", encoding="utf-8")
    (tmp_path / "kit_link").symlink_to(tmp_path / "nowhere")

    for name in ("kit_taken", "kit_link"):
        with pytest.raises(PackageRefused, match="already exists"):
            create_package("plugin", name, tmp_path)

    assert [p.name for p in (tmp_path / "kit_taken").iterdir()] == ["main.py"]
    assert (tmp_path / "kit_taken" / "main.py").read_text(encoding="utf-8") == "mine"
    assert not (tmp_path / "nowhere").exists()


@pytest.mark.parametrize(
    ("level", "name", "extends"),
    [
        ("plugin", "../escaped", None),
        ("plugin", "with-dash", None),
        ("plugin", "json", None),
        ("plugin", "base", None),
        ("plugin", "autobot_shared", None),
        ("extension", "kit_orphan", None),
        ("extension", "kit_orphan", "base"),
        ("module", "kit_child", "some_module"),
        ("plugin", "kit_bad_parent", "../x"),
    ],
)
def test_a_name_or_parent_that_is_not_allowed_creates_nothing(tmp_path, level, name, extends) -> None:
    with pytest.raises(PackageRefused):
        create_package(level, name, tmp_path, extends=extends)

    assert list(tmp_path.iterdir()) == []


def test_a_name_an_installed_module_has_is_refused_by_the_check(tmp_path) -> None:
    package = create_package("plugin", "kit_shadowed", tmp_path)
    other = package.rename(tmp_path / "json")
    _rewrite(other / "plugin.json", "kit_shadowed.main", "json.main")

    [problem] = asyncio.run(check_package(other))

    assert "another module named 'json'" in problem


def test_a_hook_that_does_nothing_fails_the_generated_test(tmp_path) -> None:
    package = create_package("plugin", "kit_forgets", tmp_path)
    _rewrite(package / "main.py", "self.calls += 1", "pass")

    found = _run_its_tests(package)

    assert found.returncode != 0 and "1 failed, 1 passed" in found.stdout, found.stdout + found.stderr


@pytest.mark.parametrize("name", ["none", "true", "false", "match", "type", "class"])
def test_a_word_python_keeps_for_itself_creates_nothing(tmp_path, name) -> None:
    with pytest.raises(PackageRefused, match="keeps for itself"):
        create_package("plugin", name, tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_a_name_like_an_imported_class_gives_a_package_that_works(tmp_path) -> None:
    package = create_package("plugin", "hook", tmp_path)

    assert asyncio.run(check_package(package)) == []


def test_a_hook_taken_without_declaring_what_it_carries_is_reported(tmp_path) -> None:
    package = create_package("plugin", "kit_undeclared", tmp_path)
    _rewrite(package / "plugin.json", '"agent:read"', "")

    problems = asyncio.run(check_package(package))

    assert "subscribes to on_tool_call without declaring agent:read" in problems


def test_a_checkout_may_have_another_name_than_the_package(tmp_path) -> None:
    checkout = create_package("plugin", "kit_checkout", tmp_path).rename(tmp_path / "my-repo")

    assert asyncio.run(check_package(checkout)) == []
    assert "2 passed" in _run_its_tests(checkout).stdout


def test_an_entry_point_in_a_subfolder_is_refused_and_says_what_to_name(tmp_path) -> None:
    package = create_package("plugin", "kit_nested", tmp_path)
    (package / "sub").mkdir()
    (package / "sub" / "main.py").write_text("raise AssertionError('this must not run')\n", encoding="utf-8")
    _rewrite(package / "plugin.json", "kit_nested.main", "kit_nested.sub.main")

    [problem] = asyncio.run(check_package(package))

    assert "'kit_nested.<module>', with <module>.py at the top" in problem


def test_the_command_says_why_and_answers_with_a_failure(tmp_path, capsys) -> None:
    assert main(["plugin", "json", "--into", str(tmp_path)]) == 1
    assert "is taken" in capsys.readouterr().err
