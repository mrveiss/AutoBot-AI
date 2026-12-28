# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests of the shared targeted-test selection, run against fixed path lists (#23083)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import targeted_tests as tt  # noqa: E402

from autobot_shared.isolated_git import git, make_repo  # noqa: E402  # the isolated git env (#18940)

ROOT = "/work"
GUARD = "repo_tests/preboard_guard_lane_21359_test.py"


def pick(changed, existing=None):
    present = set(existing) if existing is not None else None
    return tt.select_tests(changed, (lambda p: p in present) if present is not None else (lambda p: True), ROOT)


def test_a_changed_test_file_selects_itself_and_the_guard() -> None:
    sel = pick(["autobot-backend/api/chat_test.py"])
    assert sel["python"] == ["autobot-backend/api/chat_test.py", GUARD]


def test_a_test_prefixed_file_is_a_test_file() -> None:
    assert tt.is_test_file("autobot-backend/agent_loop/tests/test_abstention.py")
    assert not tt.is_test_file("autobot-backend/api/chat.py")


def test_a_changed_source_selects_its_siblings_beside_it_and_under_tests() -> None:
    assert tt.sibling_tests("autobot-backend/api/chat.py") == [
        "autobot-backend/api/chat_test.py",
        "autobot-backend/api/test_chat.py",
        "autobot-backend/api/tests/chat_test.py",
        "autobot-backend/api/tests/test_chat.py",
    ]


def test_a_sibling_that_is_not_a_file_is_dropped() -> None:
    sel = pick(["autobot-backend/api/chat.py"], existing=["autobot-backend/api/chat_test.py"])
    assert sel["python"] == ["autobot-backend/api/chat_test.py"]


def test_a_root_level_source_has_no_directory_prefix() -> None:
    assert tt.sibling_tests("conftest_helper.py")[:2] == ["conftest_helper_test.py", "test_conftest_helper.py"]


def test_the_guard_pattern_for_the_lane_script_selects_the_guard_without_a_test_file() -> None:
    sel = pick(["pipeline-scripts/preboard_guard_lane_skips.py"], existing=[GUARD])
    assert sel["python"] == [GUARD]


def test_no_change_that_selects_nothing_is_empty_and_the_verdict_says_so() -> None:
    sel = pick(["docs/README.md", "autobot-backend/api/chat.py"], existing=[])
    assert sel == {"python": [], "frontend": {}} and tt.is_empty(sel)
    assert tt.precheck_verdict(sel, [], []) == "nothing-to-check"


def test_duplicates_are_collapsed_in_order() -> None:
    sel = pick(["a/x_test.py", "a/x.py"], existing=["a/x_test.py", GUARD])
    assert sel["python"] == ["a/x_test.py", GUARD]


def test_slm_backend_tests_run_in_their_own_session() -> None:
    parts = tt.split_python(["autobot-backend/a_test.py", "autobot-slm-backend/api/b_test.py"])
    assert parts == {"backend": ["autobot-backend/a_test.py"], "slm": ["autobot-slm-backend/api/b_test.py"]}


def test_frontend_files_are_relative_to_their_package_and_other_packages_are_untouched() -> None:
    sel = pick(["autobot-frontend/src/a.vue", "autobot-frontend/package-lock.json", "docs/x.md"])
    assert sel["frontend"] == {"autobot-frontend": ["src/a.vue"]}


def test_a_shared_kit_change_selects_both_packages_with_an_absolute_path() -> None:
    sel = pick(["libs/autobot-ui/button.ts"])
    kit = f"{ROOT}/libs/autobot-ui/button.ts"
    assert sel["frontend"] == {"autobot-frontend": [kit], "autobot-slm-frontend": [kit]}


def test_pytest_failures_reads_the_short_summary() -> None:
    log = "FAILED repo_tests/a_test.py::test_x - assert 1 == 2\nERROR b/c_test.py::test_y\n1 failed\n"
    assert tt.pytest_failures(log) == ["repo_tests/a_test.py::test_x", "b/c_test.py::test_y"]


def test_vitest_failures_name_failed_assertions_and_files_that_failed_to_load() -> None:
    report = {
        "testResults": [
            {
                "name": "/w/autobot-frontend/src/a.test.ts",
                "status": "failed",
                "assertionResults": [{"status": "passed", "fullName": "ok"}, {"status": "failed", "fullName": "bad"}],
            },
            {"name": "/w/autobot-frontend/src/b.test.ts", "status": "failed", "assertionResults": []},
            {"name": "/w/autobot-frontend/src/c.test.ts", "status": "passed", "assertionResults": []},
        ]
    }
    out = tt.vitest_failures(report, "autobot-frontend")
    assert out == [
        "autobot-frontend/src/a.test.ts::bad",
        "autobot-frontend/src/b.test.ts",
    ]


def run_verdict(tmp_path: Path, selection: dict, *extra: str) -> dict:
    sel = tmp_path / "sel.json"
    sel.write_text(json.dumps(selection), encoding="utf-8")
    out = tmp_path / "result.json"
    base = ["verdict", "--pr", "9", "--head-sha", "deadbeef", "--selection", str(sel), "--out", str(out)]
    code = tt.main([*base, *extra])
    return {"code": code, **json.loads(out.read_text(encoding="utf-8"))}


def test_a_broken_step_with_no_failing_ids_is_named_and_turns_the_verdict_red() -> None:
    sel = {"python": ["a_test.py"], "frontend": {}}
    result = tt.build_result("7", "abc", sel, [], ["pytest-backend: exit 2"])
    assert result["verdict"] == "fail" and result["failed"] == ["pytest-backend: exit 2"]
    assert set(result) == {"pr", "head_sha", "selected", "failed", "verdict", "notes", "steps"}


def test_the_verdict_command_writes_the_result_and_exits_red(tmp_path: Path) -> None:
    log = tmp_path / "pytest.log"
    log.write_text("FAILED a_test.py::test_x - boom\n", encoding="utf-8")
    result = run_verdict(
        tmp_path,
        {"python": ["a_test.py"], "frontend": {}},
        "--pytest-log",
        f"pytest-backend={log}",
        "--rc",
        "pytest-backend=1",
    )
    assert result["code"] == 1
    assert result["failed"] == ["a_test.py::test_x"] and result["verdict"] == "fail" and result["notes"] == []


def test_a_selected_step_with_no_rc_is_did_not_run_never_a_vacuous_pass(tmp_path: Path) -> None:
    python = ["autobot-backend/a_test.py", "autobot-slm-backend/b_test.py"]
    sel = {"python": python, "frontend": {"autobot-frontend": ["x.ts"]}}
    result = run_verdict(tmp_path, sel)
    assert result["code"] == 1 and result["verdict"] == "fail"
    assert result["failed"] == [
        "pytest-backend: did not run",
        "pytest-slm: did not run",
        "vitest-autobot-frontend: did not run",
    ]
    assert tt.required_steps(sel) == ["pytest-backend", "pytest-slm", "vitest-autobot-frontend"]


def test_every_required_step_reporting_zero_is_a_pass(tmp_path: Path) -> None:
    sel = {"python": ["autobot-backend/a_test.py"], "frontend": {"autobot-frontend": ["x.ts"]}}
    result = run_verdict(tmp_path, sel, "--rc", "pytest-backend=0", "--rc", "vitest-autobot-frontend=0")
    assert result["code"] == 0 and result["verdict"] == "pass"


def test_a_failed_setup_step_fails_the_verdict(tmp_path: Path) -> None:
    sel = {"python": ["a_test.py"], "frontend": {}}
    result = run_verdict(tmp_path, sel, "--rc", "pytest-backend=0", "--setup-outcome", "python=failure")
    assert result["verdict"] == "fail" and "setup python: failure" in result["failed"]


def test_failing_ids_are_per_step_so_one_step_never_explains_another_steps_crash(tmp_path: Path) -> None:
    log = tmp_path / "backend.log"
    log.write_text("FAILED a_test.py::test_x - boom\n", encoding="utf-8")
    sel = {"python": ["a_test.py", "autobot-slm-backend/b_test.py"], "frontend": {}}
    result = run_verdict(
        tmp_path, sel, "--pytest-log", f"pytest-backend={log}", "--rc", "pytest-backend=1", "--rc", "pytest-slm=1"
    )
    assert result["failed"] == ["a_test.py::test_x", "pytest-slm: exit 1"]


def test_exit_5_is_tolerated_only_with_pytests_no_tests_ran_text() -> None:
    step = "pytest-backend"
    assert tt.classify_step(step, "5", "no tests ran in 0.01s\n", []) == (None, f"{step}: pytest ran no tests")
    assert tt.classify_step(step, "5", "collected 0 items", []) == (f"{step}: exit 5", None)
    assert tt.classify_step(step, "5", "", []) == (f"{step}: exit 5", None)
    assert tt.classify_step("vitest-x", "5", "no tests ran", []) == ("vitest-x: exit 5", None)


def test_every_selected_test_deselected_by_the_marker_is_a_distinct_note(tmp_path: Path) -> None:
    log = tmp_path / "b.log"
    log.write_text("1 deselected, 1 warning in 0.00s\n", encoding="utf-8")
    sel = {"python": ["a_test.py"], "frontend": {}}
    result = run_verdict(tmp_path, sel, "--pytest-log", f"pytest-backend={log}", "--rc", "pytest-backend=5")
    note = "pytest-backend: every selected test was deselected by -m"
    assert result["verdict"] == "nothing-to-check" and result["notes"] == [note], "nothing ran: not a pass"


def test_all_deselected_pytest_beside_a_vitest_that_ran_keeps_pass_with_the_note(tmp_path: Path) -> None:
    log = tmp_path / "b.log"
    log.write_text("1 deselected, 1 warning in 0.00s\n", encoding="utf-8")
    sel = {"python": ["a_test.py"], "frontend": {"autobot-frontend": ["src/a.ts"]}}
    pytest_args = ("--pytest-log", f"pytest-backend={log}", "--rc", "pytest-backend=5")
    result = run_verdict(tmp_path, sel, *pytest_args, "--rc", "vitest-autobot-frontend=0")
    assert result["verdict"] == "pass" and result["notes"] == [
        "pytest-backend: every selected test was deselected by -m"
    ]


def test_vitest_report_is_parsed_through_the_verdict_command(tmp_path: Path) -> None:
    report = tmp_path / "v.json"
    report.write_text(
        json.dumps(
            {
                "testResults": [
                    {
                        "name": "/runner/work/r/r/autobot-frontend/src/a.test.ts",
                        "status": "failed",
                        "assertionResults": [{"status": "failed", "fullName": "renders"}, {"status": "passed"}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sel = {"python": [], "frontend": {"autobot-frontend": ["src/a.ts"]}}
    result = run_verdict(
        tmp_path, sel, "--vitest-json", f"autobot-frontend={report}", "--rc", "vitest-autobot-frontend=1"
    )
    assert result["failed"] == ["autobot-frontend/src/a.test.ts::renders"] and result["verdict"] == "fail"


def test_the_verdict_command_is_green_for_an_empty_selection(tmp_path: Path) -> None:
    selection = tmp_path / "sel.json"
    selection.write_text(json.dumps({"python": [], "frontend": {}}), encoding="utf-8")
    out = tmp_path / "result.json"
    assert tt.main(["verdict", "--pr", "9", "--head-sha", "x", "--selection", str(selection), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "nothing-to-check"


def test_only_a_non_mergeable_pr_is_conflict_stale_and_infra_are_distinct_failures(tmp_path: Path) -> None:
    expect = {
        "conflict": ("conflict", "merge: conflict", 1),
        "stale": ("fail", "merge: stale", 1),
        "infra": ("fail", "merge: ref unavailable", 1),
    }
    assert set(expect) | {"ok"} == set(tt.MERGE_STATES)
    for state, (verdict, name, code) in expect.items():
        result = run_verdict(tmp_path, {"python": [], "frontend": {}}, "--merge-state", state)
        assert (result["verdict"], result["failed"], result["code"]) == (verdict, [name], code)
    assert "conflict" not in tt.GREEN_VERDICTS


def test_nothing_to_check_is_green_but_never_a_pass() -> None:
    assert tt.precheck_verdict({"python": [], "frontend": {}}, [], []) == "nothing-to-check"
    assert "pass" != "nothing-to-check" and "pass" in tt.GREEN_VERDICTS


def test_conflict_outranks_a_nothing_to_check_selection() -> None:
    assert tt.precheck_verdict({"python": [], "frontend": {}}, [], [], "conflict") == "conflict"


def _fixture_tests() -> dict[str, str]:
    """Imagined test files (path -> source): built per call, never a module-level path ledger the
    stranded-recorder guard (#15566) would read as records of real files."""
    return {
        "autobot-backend/tests/test_topic.py": "from services.chat import send\nimport os\n",
        "autobot-backend/tests/test_pkg.py": "from services import chat\n",
        "autobot-backend/tests/test_plain.py": "import services.chat as c, json\n",
        "autobot-backend/tests/test_other.py": "from services.other import thing\n",
        "autobot-backend/tests/test_comment.py": "# from services.chat import x\n",
    }


ROOTS = ["autobot-backend", "autobot_shared", "."]


def test_pythonpath_roots_come_from_pytest_ini_and_module_names_follow_them() -> None:
    assert tt.pythonpath_roots("[pytest]\npythonpath = . autobot-backend pipeline-scripts\n") == [
        ".",
        "autobot-backend",
        "pipeline-scripts",
    ]
    assert tt.module_names("autobot-backend/services/chat.py", ROOTS) == ["services.chat"]
    assert tt.module_names("autobot-backend/services/__init__.py", ROOTS) == ["services"]
    # Both are real import names: `autobot_shared` is a root and `.` holds the package (the repo's usual form).
    assert tt.module_names("autobot_shared/redis_client.py", ROOTS) == ["redis_client", "autobot_shared.redis_client"]


def test_the_importers_rule_finds_tests_by_every_import_form_and_ignores_the_rest() -> None:
    found = tt.importer_tests(["autobot-backend/services/chat.py"], _fixture_tests(), ROOTS)
    assert found == [
        "autobot-backend/tests/test_pkg.py",
        "autobot-backend/tests/test_plain.py",
        "autobot-backend/tests/test_topic.py",
    ]


def test_select_unions_siblings_and_importers_without_truncating() -> None:
    many = {f"t/test_{i}.py": "from services.chat import x\n" for i in range(500)}
    sel = tt.select_tests(
        ["autobot-backend/services/chat.py"], lambda p: p.startswith("t/"), "/w", many, ROOTS, cap=1000
    )
    assert len(sel["python"]) == 500


def test_pytest_9_all_deselected_summary_is_tolerated_but_a_run_with_results_is_not() -> None:
    step = "pytest-backend"
    deselected = "1 deselected, 1 warning in 0.00s\n"
    assert tt.classify_step(step, "5", deselected, []) == (None, f"{step}: every selected test was deselected by -m")
    assert tt.classify_step(step, "5", "2 passed, 1 deselected in 0.10s\n", []) == (f"{step}: exit 5", None)
    assert tt.classify_step(step, "5", "1 deselected\n", []) == (f"{step}: exit 5", None)  # not a summary line


def _slm_tests() -> dict[str, str]:
    """Imagined test files (path -> source): built per call, never a module-level path ledger the
    stranded-recorder guard (#15566) would read as records of real files."""
    return {
        "autobot-slm-backend/tests/test_own.py": "from services.chat import send\n",
        "autobot-backend/tests/test_own.py": "from services.chat import send\n",
        "autobot-slm-backend/tests/test_shared.py": "from redis_client import get\n",
        "autobot-backend/tests/test_shared.py": "from redis_client import get\n",
    }


SLM_ROOTS = ["autobot-backend", "autobot_shared", ".", "autobot-slm-backend"]


def test_slm_modules_match_only_slm_tests_and_backend_modules_only_backend_tests() -> None:
    slm = tt.importer_tests(["autobot-slm-backend/services/chat.py"], _slm_tests(), SLM_ROOTS)
    assert slm == ["autobot-slm-backend/tests/test_own.py"]
    backend = tt.importer_tests(["autobot-backend/services/chat.py"], _slm_tests(), SLM_ROOTS)
    assert backend == ["autobot-backend/tests/test_own.py"]


def test_a_shared_module_reaches_both_backends_tests() -> None:
    found = tt.importer_tests(["autobot_shared/redis_client.py"], _slm_tests(), SLM_ROOTS)
    assert found == ["autobot-backend/tests/test_shared.py", "autobot-slm-backend/tests/test_shared.py"]


def test_a_backend_selection_over_the_cap_is_dropped_and_too_broad_but_the_frontend_still_runs(tmp_path: Path) -> None:
    many = {f"t/test_{i}.py": "from services.chat import x\n" for i in range(5)}
    changed = ["autobot-backend/services/chat.py", "autobot-frontend/src/a.ts"]
    sel = tt.select_tests(changed, lambda p: p in many, "/w", many, ROOTS, cap=3)  # no sibling test exists
    assert sel == {
        "python": [],
        "frontend": {"autobot-frontend": ["src/a.ts"]},
        "too_broad": {"backend": {"count": 5, "cap": 3}},
    }
    assert tt.required_steps(sel) == ["vitest-autobot-frontend"] and not tt.is_empty(sel)
    passing = run_verdict(tmp_path, sel, "--rc", "vitest-autobot-frontend=0")
    assert passing["verdict"] == "too-broad" and passing["code"] == 0 and passing["failed"] == []
    assert passing["selected"]["too_broad"] == {"backend": {"count": 5, "cap": 3}}
    assert passing["steps"] == {"vitest-autobot-frontend": "0"}, "the frontend result is in the artifact"
    assert "too-broad" in tt.GREEN_VERDICTS and passing["verdict"] != "pass"


def test_a_failing_vitest_beside_a_too_broad_python_part_is_a_fail(tmp_path: Path) -> None:
    broad = {"backend": {"count": 9, "cap": 3}}
    sel = {"python": [], "frontend": {"autobot-frontend": ["src/a.ts"]}, "too_broad": broad}
    result = run_verdict(tmp_path, sel, "--rc", "vitest-autobot-frontend=1")
    assert result["verdict"] == "fail" and result["code"] == 1


def test_the_slm_part_has_its_own_cap_and_the_backend_part_still_runs() -> None:
    tests = {f"autobot-slm-backend/tests/test_{i}.py": "from services.chat import x\n" for i in range(5)}
    tests["autobot-backend/tests/test_b.py"] = "from services.chat import x\n"
    changed = ["autobot-slm-backend/services/chat.py", "autobot-backend/services/chat.py"]
    sel = tt.select_tests(changed, lambda p: p in tests, "/w", tests, SLM_ROOTS, cap=10, slm_cap=3)  # no siblings
    assert sel["python"] == ["autobot-backend/tests/test_b.py"]
    assert sel["too_broad"] == {"slm": {"count": 5, "cap": 3}}


def test_the_caps_are_env_backed_with_defaults_150_and_40(monkeypatch) -> None:
    assert (tt.DEFAULT_MAX_TESTS, tt.DEFAULT_MAX_SLM_TESTS) == (150, 40)
    assert (tt.ENV_MAX_TESTS, tt.ENV_MAX_SLM_TESTS) == ("PR_PRECHECK_MAX_TESTS", "PR_PRECHECK_MAX_SLM_TESTS")
    monkeypatch.delenv("PR_PRECHECK_MAX_TESTS", raising=False)
    assert tt.env_cap(tt.ENV_MAX_TESTS, tt.DEFAULT_MAX_TESTS) == 150
    monkeypatch.setenv("PR_PRECHECK_MAX_TESTS", "7")
    assert tt.env_cap(tt.ENV_MAX_TESTS, tt.DEFAULT_MAX_TESTS) == 7


def test_a_malformed_cap_fails_select_loudly_naming_the_variable(monkeypatch, capsys, tmp_path: Path) -> None:
    for value in ("many", "0", "-3"):
        monkeypatch.setenv("PR_PRECHECK_MAX_SLM_TESTS", value)
        code = tt.main(["select", "--base", "a", "--head", "b", "--out", str(tmp_path / "s.json")])
        out = capsys.readouterr().out
        assert code == 1 and "PR_PRECHECK_MAX_SLM_TESTS" in out and "::error" in out


def test_from_import_as_emits_only_the_imported_name_not_the_alias() -> None:
    names = tt.imported_names("from a.b import d as e\nfrom a.b import (x as y, z)\n")
    assert {"a.b", "a.b.d", "a.b.x", "a.b.z"} <= names
    assert not {"a.b.e", "a.b.as", "a.b.y"} & names


def test_a_parenthesised_multi_line_import_is_joined_before_matching() -> None:
    text = "from services import (\n    other,  # a comment\n    chat,\n)\nfrom a import b \\\n    , c\n"
    names = tt.imported_names(text)
    assert {"services.other", "services.chat", "a.b", "a.c"} <= names and "services" in names
    assert "comment" not in "".join(names)


def test_a_missing_selection_is_a_broken_step_never_nothing_to_check(tmp_path: Path) -> None:
    out = tmp_path / "result.json"
    args = ["verdict", "--pr", "1", "--head-sha", "x", "--selection", str(tmp_path / "gone.json"), "--out", str(out)]
    code = tt.main(args)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1 and result["verdict"] == "fail" and result["failed"] == ["select: did not produce a selection"]


def test_a_failed_select_step_outcome_fails_the_verdict(tmp_path: Path) -> None:
    result = run_verdict(tmp_path, {"python": [], "frontend": {}}, "--setup-outcome", "select=failure")
    assert result["verdict"] == "fail" and result["failed"] == ["setup select: failure"]


def test_git_path_lists_are_read_nul_delimited_so_unusual_names_arrive_intact(tmp_path: Path, monkeypatch) -> None:
    names = ["tests/test a_test.py", "tests/t\u00e9st_\u00fc_test.py", "tests/plain_test.py", "tests/cr\r_test.py"]
    make_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/seed.txt").write_text("x", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "seed")
    git(tmp_path, "checkout", "-q", "-b", "feat")
    for name in names:
        (tmp_path / name).write_text("def test_x():\n    pass\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "tests")
    monkeypatch.chdir(tmp_path)
    assert sorted(tt.changed_files("main", "feat")) == sorted(names)
    assert sorted(tt.load_tests()) == sorted(names)


def test_the_selection_lists_are_written_nul_delimited(tmp_path: Path, monkeypatch) -> None:
    make_repo(tmp_path)
    (tmp_path / "a_test.py").write_text("", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "seed")
    git(tmp_path, "checkout", "-q", "-b", "feat")
    (tmp_path / "test b_test.py").write_text("", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "more")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    listed = (tmp_path / "sel.json.backend.txt").read_text(encoding="utf-8")
    assert listed.split("\0")[:-1] == ["test b_test.py"] and "\n" not in listed


def test_a_vitest_config_change_is_never_a_related_target_but_a_source_change_is() -> None:
    config = [
        "autobot-frontend/vitest.config.ts",
        "autobot-slm-frontend/vite.config.mjs",
        "libs/autobot-ui/vite.config.ts",
    ]
    assert tt.frontend_targets(config, ROOT) == {}, "a config-only change must not trigger vitest's full-suite rerun"
    mixed = tt.frontend_targets(["autobot-frontend/vitest.config.ts", "autobot-frontend/src/a.ts"], ROOT)
    assert mixed == {"autobot-frontend": ["src/a.ts"]}
    assert tt.is_empty(pick(config)), "a config-only change is nothing-to-check, loudly, not a full run"
    assert tt.frontend_targets(["autobot-frontend/src/vitest_config_helper.ts"], ROOT) == {
        "autobot-frontend": ["src/vitest_config_helper.ts"]
    }


def _vitest_run(tmp_path: Path, report: str | None, rc: str) -> dict:
    sel = {"python": [], "frontend": {"autobot-frontend": ["src/a.ts"]}}
    args = ["--rc", f"vitest-autobot-frontend={rc}"]
    if report is not None:
        path = tmp_path / "v.json"
        path.write_text(report, encoding="utf-8")
        args += ["--vitest-json", f"autobot-frontend={path}"]
    else:
        args += ["--vitest-json", f"autobot-frontend={tmp_path / 'absent.json'}"]
    return run_verdict(tmp_path, sel, *args)


def test_a_vitest_run_that_ran_no_test_is_nothing_to_check_never_a_pass(tmp_path: Path) -> None:
    result = _vitest_run(tmp_path, json.dumps({"numTotalTests": 0, "testResults": []}), "0")
    assert result["verdict"] == "nothing-to-check" and result["code"] == 0
    assert result["notes"] == ["vitest-autobot-frontend: vitest ran no test"]


def test_a_vitest_exit_0_without_a_report_is_unproven_not_a_pass(tmp_path: Path) -> None:
    result = _vitest_run(tmp_path, None, "0")
    assert result["verdict"] == "nothing-to-check"
    assert "no test is proven to have run" in result["notes"][0]


def test_a_vitest_run_with_a_passing_test_stays_a_pass(tmp_path: Path) -> None:
    ran = {"testResults": [{"name": "/w/autobot-frontend/a.test.ts", "assertionResults": [{"status": "passed"}]}]}
    assert _vitest_run(tmp_path, json.dumps(ran), "0")["verdict"] == "pass"
    skipped = {"testResults": [{"name": "/w/autobot-frontend/a.test.ts", "assertionResults": [{"status": "skipped"}]}]}
    assert _vitest_run(tmp_path, json.dumps(skipped), "0")["verdict"] == "nothing-to-check"


def test_a_truncated_vitest_report_still_writes_a_red_verdict_with_the_exit_code(tmp_path: Path) -> None:
    result = _vitest_run(tmp_path, "{", "124")
    assert result["verdict"] == "fail" and result["code"] == 1
    assert result["failed"] == [
        "vitest-autobot-frontend: exit 124",
        "vitest-autobot-frontend: report unreadable (truncated or not JSON)",
    ]
    assert _vitest_run(tmp_path, "[1]", "0")["failed"] == [
        "vitest-autobot-frontend: report unreadable (truncated or not JSON)"
    ]


def test_a_valid_report_still_contributes_its_ids_beside_an_unreadable_one(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    bad = tmp_path / "bad.json"
    good.write_text(
        json.dumps(
            {
                "testResults": [
                    {
                        "name": "/w/autobot-frontend/a.test.ts",
                        "assertionResults": [{"status": "failed", "fullName": "x"}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    bad.write_text("{", encoding="utf-8")
    sel = {"python": [], "frontend": {"autobot-frontend": ["a.ts"], "autobot-slm-frontend": ["b.ts"]}}
    result = run_verdict(
        tmp_path,
        sel,
        "--vitest-json",
        f"autobot-frontend={good}",
        "--vitest-json",
        f"autobot-slm-frontend={bad}",
        "--rc",
        "vitest-autobot-frontend=1",
        "--rc",
        "vitest-autobot-slm-frontend=124",
    )
    assert (
        "autobot-frontend/a.test.ts::x" in result["failed"]
        and "vitest-autobot-slm-frontend: exit 124" in result["failed"]
    )


def test_a_vitest_report_of_the_wrong_shape_is_unreadable_never_a_crash(tmp_path: Path) -> None:
    for text in (
        '{"testResults": [1]}',
        '{"testResults": "x"}',
        '{"testResults": [{"assertionResults": ["a"]}]}',
        '{"testResults": [{"assertionResults": {}}]}',
    ):
        report = tmp_path / "v.json"
        report.write_text(text, encoding="utf-8")
        assert tt.read_vitest(str(report), "autobot-frontend") == ([], "unreadable"), text


def test_the_precheck_select_runs_the_stack_selector_and_keeps_the_guards_it_reaches(
    tmp_path: Path, monkeypatch
) -> None:
    make_repo(tmp_path)
    (tmp_path / "mod.py").write_text("", encoding="utf-8")
    (tmp_path / "repo_tests").mkdir()
    (tmp_path / "repo_tests" / "mod_guard_test.py").write_text("import mod\n", encoding="utf-8")
    (tmp_path / "other_test.py").write_text("import mod\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "seed")
    git(tmp_path, "checkout", "-q", "-b", "feat")
    (tmp_path / "mod.py").write_text("X = 1\n", encoding="utf-8")
    git(tmp_path, "commit", "-q", "-am", "edit")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    selected = json.loads(out.read_text(encoding="utf-8"))["python"]
    assert "other_test.py" in selected, "an importer, as the stack selector finds it"
    assert "repo_tests/mod_guard_test.py" in selected, "the pre-check runs no other guard, so it keeps them"
    assert tt.stack_selection(["mod.py"], tt.load_tests(), tt.load_sources(), ["."])[0] == ["other_test.py"]


def test_a_full_answer_from_the_stack_selector_is_too_broad_in_the_precheck_never_a_pass(
    tmp_path: Path, monkeypatch
) -> None:
    make_repo(tmp_path)
    (tmp_path / "a.py").write_text("", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "seed")
    git(tmp_path, "checkout", "-q", "-b", "feat")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")  # a full-suite trigger
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "ini")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "sel.json"
    assert tt.main(["select", "--base", "main", "--head", "feat", "--out", str(out)]) == 0
    selection = json.loads(out.read_text(encoding="utf-8"))
    assert selection["python"] == [] and "pytest.ini" in selection["too_broad"]["full"]["reason"]
    assert tt.precheck_verdict(selection, [], []) == "too-broad"
