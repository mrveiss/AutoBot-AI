# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stack-run selection (#23551): each full-suite fallback, transitive and path-reference selection, the safety net."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import targeted_scope as ts  # noqa: E402
import targeted_tests as tt  # noqa: E402
from targeted_tests_test import ROOTS  # noqa: E402  # defined once, beside the other selection tests

from autobot_shared.isolated_git import git as isolated_git  # noqa: E402
from autobot_shared.isolated_git import make_repo  # noqa: E402

BACKEND = "autobot-backend/"


def _tests() -> dict[str, str]:
    """Imagined test files (path -> source), built per call (the stranded-recorder guard, #15566)."""
    return {
        BACKEND + "tests/test_direct.py": "from services.leaf import run\n",
        BACKEND + "tests/test_via_middle.py": "import services.middle\n",
        BACKEND + "tests/test_via_two.py": "from services import top\n",
        BACKEND + "tests/test_unrelated.py": "import os\n",
        BACKEND + "tests/test_by_path.py": "subprocess.run(['python', 'scripts/tool_runner.py'])\n",
        BACKEND + "tests/test_by_stem.py": "importlib.import_module('dynamic_loader')\n" + "x = 'dynamic_loader'\n",
    }


def _sources() -> dict[str, str]:
    return {
        BACKEND + "services/leaf.py": "VALUE = 1\n",
        BACKEND + "services/middle.py": "from services.leaf import VALUE\n",
        BACKEND + "services/top.py": "import services.middle\n",
        BACKEND + "services/island.py": "import json\n",
    }


def _select(changed: list[str], ordinal: int | None = None):
    return tt.stack_selection(changed, _tests(), _sources(), ROOTS, ordinal)


@pytest.mark.parametrize(
    "path",
    [
        "conftest.py",
        "autobot-backend/testkit/helper.py",
        "requirements-ci-test.txt",
        "autobot-backend/requirements.txt",
        "requirements-ci/base.txt",
        "constraints/py312.txt",
        "pytest.ini",
        "pyproject.toml",
        "libs/x/pyproject.toml",
        "setup.cfg",
        "tox.ini",
        ".github/workflows/ci.yml",
        ".github/actions/setup-python-suite/action.yml",
        "pipeline-scripts/targeted_scope.py",
    ],
)
def test_each_fallback_trigger_runs_the_full_suite(path: str) -> None:
    paths, reason = _select([BACKEND + "services/leaf.py", path])
    assert paths is None
    assert path in reason


@pytest.mark.parametrize(
    "path",
    [".github/dependabot.yml", ".github/CODEOWNERS", ".github/ISSUE_TEMPLATE/bug.md", ".github/filters-readme.md"],
)
def test_other_github_files_are_not_a_full_suite_trigger(path: str) -> None:
    paths, reason = _select([BACKEND + "services/leaf.py", path])
    assert reason == ""
    assert BACKEND + "tests/test_direct.py" in (paths or [])


@pytest.mark.parametrize("path", [".github/filters/python-paths.yml", ".github/filters/satellite-paths.yml"])
def test_a_path_filter_file_runs_the_full_suite(path: str) -> None:
    assert _select([path])[0] is None


def test_a_nested_conftest_selects_only_its_own_subtree() -> None:
    tests = {**_tests(), "autobot-slm-backend/tests/test_slm.py": "import os\n"}
    found = ts.conftest_tests([BACKEND + "tests/conftest.py"], tests)
    assert found == sorted(p for p in tests if p.startswith(BACKEND + "tests/"))
    assert ts.conftest_tests(["conftest.py", "autobot-slm-backend/other.py"], tests) == []


def test_a_changed_nested_conftest_alone_is_a_selection_not_a_fallback() -> None:
    paths, reason = _select([BACKEND + "tests/conftest.py"])
    assert reason == ""
    assert paths and all(p.startswith(BACKEND + "tests/") for p in paths)


def test_a_conftest_with_no_tests_beneath_it_falls_back() -> None:
    assert _select(["autobot-backend/empty_dir/conftest.py"])[0] is None


def test_an_unset_repo_variable_means_the_default_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_FULL_EVERY, "")
    assert ts.full_every() == ts.DEFAULT_FULL_EVERY


def test_a_python_change_nothing_reaches_falls_back_and_says_so() -> None:
    paths, reason = _select([BACKEND + "services/island.py", "docs/guide.md"])
    assert reason.startswith("selector returned nothing")
    assert paths is None


def test_a_direct_importer_is_selected() -> None:
    paths, _ = _select([BACKEND + "services/leaf.py"])
    assert BACKEND + "tests/test_direct.py" in paths


def test_a_transitive_importer_is_selected_through_every_hop() -> None:
    paths, _ = _select([BACKEND + "services/leaf.py"])
    assert BACKEND + "tests/test_via_middle.py" in paths
    assert BACKEND + "tests/test_via_two.py" in paths
    assert BACKEND + "tests/test_unrelated.py" not in paths


def test_a_module_nothing_imports_selects_nothing_by_import() -> None:
    assert tt.importer_tests([BACKEND + "services/island.py"], _tests(), ROOTS, _sources()) == []


def test_the_direct_rule_is_unchanged_without_sources() -> None:
    found = tt.importer_tests([BACKEND + "services/leaf.py"], _tests(), ROOTS)
    assert found == [BACKEND + "tests/test_direct.py"]


def test_a_test_naming_a_changed_file_by_path_is_selected() -> None:
    paths, _ = _select([BACKEND + "services/leaf.py", "scripts/tool_runner.py"])
    assert BACKEND + "tests/test_by_path.py" in paths


def test_a_test_loading_a_changed_module_by_quoted_stem_is_selected() -> None:
    paths, _ = _select([BACKEND + "services/leaf.py", "scripts/dynamic_loader.py"])
    assert BACKEND + "tests/test_by_stem.py" in paths


def test_a_generic_or_short_name_is_searched_with_its_parent_not_alone() -> None:
    assert ts.path_ref_needles(["scripts/utils.py", "a/b.py"], tt.is_test_file) == ["scripts/utils.py", "a/b.py"]


def test_a_docs_only_stack_selects_nothing_and_does_not_fall_back() -> None:
    paths, reason = _select(["docs/guide.md"])
    assert (paths, reason) == ([], "")


def test_a_deleted_module_still_selects_its_importers() -> None:
    sources = {k: v for k, v in _sources().items() if not k.endswith("leaf.py")}
    paths, _ = tt.stack_selection([BACKEND + "services/leaf.py"], _tests(), sources, ROOTS)
    assert BACKEND + "tests/test_direct.py" in paths


def test_repo_tests_are_never_listed_because_they_always_run() -> None:
    tests = {**_tests(), "repo_tests/guard_test.py": "from services.leaf import run\n"}
    paths, _ = tt.stack_selection([BACKEND + "services/leaf.py"], tests, _sources(), ROOTS)
    assert not [p for p in paths if p.startswith("repo_tests/")]


def test_a_changed_test_alone_is_not_an_empty_selection() -> None:
    tests = {"repo_tests/guard_test.py": "x = 1\n"}
    paths, reason = tt.stack_selection(["repo_tests/guard_test.py"], tests, {}, ROOTS)
    assert (paths, reason) == ([], "")


def test_the_safety_net_runs_the_full_suite_every_nth_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_FULL_EVERY, "3")
    assert [ts.safety_net_due(n) for n in (None, 1, 2, 3, 6)] == [False, False, False, True, True]
    paths, reason = _select([BACKEND + "services/leaf.py"], ordinal=6)
    assert paths is None
    assert reason.startswith("safety-net")


def test_a_malformed_safety_net_interval_is_a_loud_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_FULL_EVERY, "0")
    with pytest.raises(ValueError, match=ts.ENV_FULL_EVERY):
        ts.full_every()


def test_extra_fallback_globs_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_FULL_GLOBS, "scripts/special/*")
    assert ts.trigger_paths(["scripts/special/a.py", "scripts/other.py"]) == ["scripts/special/a.py"]


def test_a_selector_failure_prints_full(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("git unavailable")

    monkeypatch.setattr(tt, "changed_files", boom)
    args = tt.argparse.Namespace(files_from=None, base="a", head="b", ordinal=None)
    assert tt.cmd_stack(args) == 0
    captured = capsys.readouterr()
    assert captured.out == "FULL\n"
    assert "selector failed: RuntimeError" in captured.err


def test_an_empty_python_diff_selection_prints_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = tmp_path / "changed.txt"
    listing.write_text("autobot-backend/services/nowhere.py\n", encoding="utf-8")
    monkeypatch.setattr(tt, "load_tests", _tests)
    monkeypatch.setattr(tt, "load_sources", _sources)
    args = tt.argparse.Namespace(files_from=str(listing), base="", head="", ordinal=None)
    assert tt.cmd_stack(args) == 0
    assert capsys.readouterr().out == "FULL\n"


def test_a_selection_prints_one_path_per_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = tmp_path / "changed.txt"
    listing.write_text(BACKEND + "services/leaf.py\n", encoding="utf-8")
    monkeypatch.setattr(tt, "load_tests", _tests)
    monkeypatch.setattr(tt, "load_sources", _sources)
    args = tt.argparse.Namespace(files_from=str(listing), base="", head="", ordinal=None)
    assert tt.cmd_stack(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == sorted(lines)
    assert BACKEND + "tests/test_via_two.py" in lines


SHARED = "autobot_shared/"


def _shared_tests() -> dict[str, str]:
    return {
        BACKEND + "tests/test_uses_leaf.py": "from autobot_shared.leaf_helper import go\n",
        BACKEND + "tests/test_uses_hub.py": "from autobot_shared.hub_helper import go\n",
        BACKEND + "tests/test_other_hub.py": "import autobot_shared.hub_helper\n",
        BACKEND + "tests/test_nothing.py": "import os\n",
    }


def _shared_sources() -> dict[str, str]:
    return {
        SHARED + "leaf_helper.py": "VALUE = 1\n",
        SHARED + "hub_helper.py": "VALUE = 2\n",
    }


def _shared_select(changed: list[str], sources: dict[str, str] | None = None):
    return tt.stack_selection(changed, _shared_tests(), sources or _shared_sources(), ROOTS)


def test_a_leaf_shared_change_selects_only_its_importers() -> None:
    paths, reason = _shared_select([SHARED + "leaf_helper.py"])
    assert reason == ""
    assert paths == [BACKEND + "tests/test_uses_leaf.py"]


def test_a_hub_shared_change_over_the_cap_runs_the_full_suite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_MAX_CLOSURE, "1")
    paths, reason = _shared_select([SHARED + "hub_helper.py"])
    assert paths is None
    assert "cap 1" in reason


def test_a_hub_shared_change_within_the_cap_is_a_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_MAX_CLOSURE, "2")
    assert _shared_select([SHARED + "hub_helper.py"])[1] == ""


def test_a_malformed_closure_cap_is_a_loud_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ts.ENV_MAX_CLOSURE, "many")
    with pytest.raises(ValueError, match=ts.ENV_MAX_CLOSURE):
        ts.max_closure()


@pytest.mark.parametrize("conftest", ["conftest.py", BACKEND + "tests/conftest.py"])
def test_shared_code_a_conftest_imports_runs_the_full_suite(conftest: str) -> None:
    sources = {**_shared_sources(), conftest: "from autobot_shared.leaf_helper import VALUE\n"}
    paths, reason = _shared_select([SHARED + "leaf_helper.py"], sources)
    assert paths is None
    assert conftest in reason


def test_a_changed_shared_test_file_is_not_a_trigger() -> None:
    tests = {**_shared_tests(), SHARED + "leaf_helper_test.py": "import os\n"}
    paths, reason = tt.stack_selection([SHARED + "leaf_helper_test.py"], tests, _shared_sources(), ROOTS)
    assert reason == ""
    assert paths == [SHARED + "leaf_helper_test.py"]


def test_an_import_graph_failure_prints_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("graph unreadable")

    listing = tmp_path / "changed.txt"
    listing.write_text(SHARED + "leaf_helper.py\n", encoding="utf-8")
    monkeypatch.setattr(tt, "load_tests", _shared_tests)
    monkeypatch.setattr(tt, "load_sources", _shared_sources)
    monkeypatch.setattr(tt, "reached_sources", boom)
    args = tt.argparse.Namespace(files_from=str(listing), base="", head="", ordinal=None)
    assert tt.cmd_stack(args) == 0
    captured = capsys.readouterr()
    assert captured.out == "FULL\n"
    assert "selector failed: RuntimeError" in captured.err


@pytest.mark.parametrize(
    "path",
    [
        "scripts/x.js",
        "autobot-frontend/vite.config.ts",
        "slm-frontend/x.ts",
        "scripts/ci/tool.sh",
        "autobot-backend/migrations/001.sql",
        "config/app.json",
        "templates/unit.service.j2",
    ],
)
def test_a_non_doc_non_python_diff_that_selects_nothing_runs_the_full_suite(path: str) -> None:
    paths, reason = _select([path])
    assert paths is None
    assert reason.startswith("selector returned nothing")


@pytest.mark.parametrize(
    "path", ["docs/a/b.txt", "README.md", "autobot-frontend/src/App.vue", "autobot-frontend/src/x.ts"]
)
def test_documentation_and_frontend_code_are_legitimately_empty(path: str) -> None:
    assert _select([path]) == ([], "")


def test_a_root_conftest_reached_by_a_source_change_runs_the_full_suite() -> None:
    sources = {**_sources(), "conftest.py": "from services.leaf import VALUE\n"}
    paths, reason = tt.stack_selection([BACKEND + "services/leaf.py"], _tests(), sources, ROOTS)
    assert paths is None
    assert reason == "the change reaches a conftest: conftest.py"


def test_a_nested_conftest_reached_by_a_source_change_adds_its_subtree() -> None:
    conftest = BACKEND + "tests/conftest.py"
    tests = {**_tests(), BACKEND + "tests/test_unrelated_two.py": "import os\n", "elsewhere/test_x.py": "import os\n"}
    sources = {**_sources(), conftest: "from services.island import X\n"}
    paths, reason = tt.stack_selection([BACKEND + "services/island.py"], tests, sources, ROOTS)
    assert reason == ""
    assert paths == sorted(p for p in tests if p.startswith(BACKEND + "tests/"))


def test_a_renamed_module_selects_the_importers_of_its_old_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    make_repo(tmp_path)
    (tmp_path / "old_module.py").write_text("VALUE = 1\n" * 20, encoding="utf-8")
    isolated_git(tmp_path, "add", "-A")
    isolated_git(tmp_path, "commit", "-q", "-m", "base")
    isolated_git(tmp_path, "mv", "old_module.py", "new_module.py")
    isolated_git(tmp_path, "commit", "-q", "-m", "rename")
    changed = tt.changed_files("HEAD~1", "HEAD", include_deleted=True, dots="..")
    assert sorted(changed) == ["new_module.py", "old_module.py"]
    paths, reason = tt.stack_selection(
        changed, {"test_user.py": "import old_module\n"}, {"old_module.py": "", "new_module.py": ""}, ["."]
    )
    assert (paths, reason) == (["test_user.py"], "")


def test_a_changed_paths_listing_splits_on_newline_and_nul_not_whitespace(tmp_path: Path) -> None:
    listing = tmp_path / "changed.txt"
    listing.write_text("a dir/one.py\ntwo.py\0three.py\n", encoding="utf-8")
    assert tt._read_listing(str(listing)) == ["a dir/one.py", "two.py", "three.py"]


def test_an_empty_changed_list_runs_the_full_suite() -> None:
    paths, reason = _select([])
    assert paths is None
    assert reason.startswith("selector returned nothing")


@pytest.mark.parametrize("change", ["delete", "rename"])
def test_the_precheck_select_reaches_the_importers_of_a_removed_module(change, tmp_path, monkeypatch) -> None:
    make_repo(tmp_path)
    (tmp_path / "old_mod.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "uses_test.py").write_text("import old_mod\n", encoding="utf-8")
    isolated_git(tmp_path, "add", "-A")
    isolated_git(tmp_path, "commit", "-q", "-m", "seed")
    isolated_git(tmp_path, "checkout", "-q", "-b", "feat")
    if change == "delete":
        isolated_git(tmp_path, "rm", "-q", "old_mod.py")
    else:
        isolated_git(tmp_path, "mv", "old_mod.py", "new_mod.py")
    isolated_git(tmp_path, "commit", "-q", "-m", change)
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    assert "uses_test.py" in json.loads(out.read_text(encoding="utf-8"))["python"]


def test_deleting_a_fallback_file_is_still_too_broad_in_the_precheck(tmp_path, monkeypatch) -> None:
    make_repo(tmp_path)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    isolated_git(tmp_path, "add", "-A")
    isolated_git(tmp_path, "commit", "-q", "-m", "seed")
    isolated_git(tmp_path, "checkout", "-q", "-b", "feat")
    isolated_git(tmp_path, "rm", "-q", "pytest.ini")
    isolated_git(tmp_path, "commit", "-q", "-m", "drop ini")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    assert "pytest.ini" in json.loads(out.read_text(encoding="utf-8"))["too_broad"]["full"]["reason"]


def test_an_over_cap_precheck_part_falls_back_to_the_direct_rule(tmp_path, monkeypatch) -> None:
    make_repo(tmp_path)
    (tmp_path / "leaf.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "middle.py").write_text("import leaf\n", encoding="utf-8")
    (tmp_path / "leaf_test.py").write_text("import leaf\n", encoding="utf-8")
    (tmp_path / "middle_test.py").write_text("import middle\n", encoding="utf-8")
    isolated_git(tmp_path, "add", "-A")
    isolated_git(tmp_path, "commit", "-q", "-m", "seed")
    isolated_git(tmp_path, "checkout", "-q", "-b", "feat")
    (tmp_path / "leaf.py").write_text("X = 2\n", encoding="utf-8")
    isolated_git(tmp_path, "commit", "-q", "-am", "edit")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(tt.ENV_MAX_TESTS, "1")  # the transitive selection is 2 files, the direct one 1
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    selection = json.loads(out.read_text(encoding="utf-8"))
    assert selection["python"] == ["leaf_test.py"]
    assert selection["too_broad"] == {"backend": {"count": 2, "cap": 1, "direct": 1}}
    assert tt.precheck_verdict(selection, [], []) == "too-broad"


@pytest.mark.parametrize("keep_guards, full", [(False, True), (True, False)])
def test_any_stack_selection_over_the_cap_runs_the_full_suite(
    keep_guards: bool, full: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stack run over the cap is FULL whatever changed; the pre-check keeps its own per-part caps (#23643)."""
    monkeypatch.setenv("TEST_SELECTION_MAX_CLOSURE", "1")
    tests = {**_tests(), BACKEND + "tests/second_test.py": "from services import leaf\n"}
    paths, reason = tt.stack_selection(
        [BACKEND + "services/leaf.py"], tests, _sources(), ROOTS, keep_guards=keep_guards
    )
    assert (paths is None) is full
    assert ("cap 1" in reason) is full
