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

ROOT = "/work"
GUARD = "repo_tests/preboard_guard_lane_21359_test.py"


def pick(changed, existing=None):
    present = set(existing) if existing is not None else None
    return tt.select(changed, (lambda p: p in present) if present is not None else (lambda p: True), ROOT)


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
    assert tt.verdict_of(sel, [], []) == "nothing-to-check"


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


def test_a_broken_step_with_no_failing_ids_is_named_and_turns_the_verdict_red() -> None:
    sel = {"python": ["a_test.py"], "frontend": {}}
    result = tt.build_result("7", "abc", sel, [], ["merge: exit 1"])
    assert result["verdict"] == "fail" and result["failed"] == ["merge: exit 1"]
    assert set(result) == {"pr", "head_sha", "selected", "failed", "verdict"}


def test_a_step_explained_by_failing_ids_is_not_also_broken_and_pytest_no_tests_is_fine() -> None:
    ids = {"pytest": ["a::b"], "vitest": []}
    assert not tt.step_broken("pytest-backend", "1", ids)
    assert tt.step_broken("vitest-autobot-frontend", "1", ids)
    assert not tt.step_broken("pytest-slm", "5", {"pytest": [], "vitest": []})
    assert tt.step_broken("merge", "1", ids)


def test_the_verdict_command_writes_the_result_and_exits_red(tmp_path: Path) -> None:
    selection = tmp_path / "sel.json"
    selection.write_text(json.dumps({"python": ["a_test.py"], "frontend": {}}), encoding="utf-8")
    log = tmp_path / "pytest.log"
    log.write_text("FAILED a_test.py::test_x - boom\n", encoding="utf-8")
    out = tmp_path / "result.json"
    code = tt.main(
        [
            "verdict",
            "--pr",
            "9",
            "--head-sha",
            "deadbeef",
            "--selection",
            str(selection),
            "--out",
            str(out),
            "--pytest-log",
            str(log),
            "--rc",
            "pytest-backend=1",
        ]
    )
    assert code == 1
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "pr": "9",
        "head_sha": "deadbeef",
        "selected": {"python": ["a_test.py"], "frontend": {}},
        "failed": ["a_test.py::test_x"],
        "verdict": "fail",
    }


def test_the_verdict_command_is_green_for_an_empty_selection(tmp_path: Path) -> None:
    selection = tmp_path / "sel.json"
    selection.write_text(json.dumps({"python": [], "frontend": {}}), encoding="utf-8")
    out = tmp_path / "result.json"
    assert tt.main(["verdict", "--pr", "9", "--head-sha", "x", "--selection", str(selection), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "nothing-to-check"


def test_a_pull_request_that_does_not_merge_is_the_conflict_verdict_and_fails(tmp_path: Path) -> None:
    out = tmp_path / "result.json"
    args = ["verdict", "--pr", "9", "--head-sha", "x", "--selection", str(tmp_path / "none.json"), "--out", str(out)]
    assert tt.main([*args, "--merge-state", "conflict"]) == 1
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["verdict"] == "conflict" and result["failed"] == ["merge: conflict"]
    assert "conflict" in tt.MERGE_STATES and "conflict" not in tt.GREEN_VERDICTS


def test_a_stale_merge_ref_is_refused_as_a_failure_never_tested(tmp_path: Path) -> None:
    sel = {"python": [], "frontend": {}}
    result = tt.build_result("9", "x", sel, [], [], "stale")
    assert result["verdict"] == "fail" and result["failed"] == ["merge: stale"]


def test_conflict_outranks_a_nothing_to_check_selection() -> None:
    assert tt.verdict_of({"python": [], "frontend": {}}, [], [], "conflict") == "conflict"
