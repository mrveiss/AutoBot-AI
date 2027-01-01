# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Tests for scripts/test_first_remediation.py — covers the limit-detection
and safety-guard logic without requiring GitHub or a live Claude session.
"""

# Import the module under test
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "scripts"))
import test_first_remediation as tfr  # noqa: E402

# ---------------------------------------------------------------------------
# Destructive command guard
# ---------------------------------------------------------------------------


class TestBlockedCommands:
    def test_rm_rf_is_blocked(self):
        assert tfr._is_destructive("rm -rf /some/path")

    def test_rsync_delete_is_blocked(self):
        assert tfr._is_destructive("rsync --delete -avz /src/ /dst/")

    def test_git_reset_hard_is_blocked(self):
        assert tfr._is_destructive("git reset --hard HEAD~1")

    def test_git_clean_fd_is_blocked(self):
        assert tfr._is_destructive("git clean -fd")

    def test_safe_rm_not_blocked(self):
        assert not tfr._is_destructive("rm somefile.txt")

    def test_git_status_not_blocked(self):
        assert not tfr._is_destructive("git status")

    def test_rsync_without_delete_not_blocked(self):
        assert not tfr._is_destructive("rsync -avz /src/ /dst/")

    def test_pytest_not_blocked(self):
        assert not tfr._is_destructive("python3 -m pytest -x")


# ---------------------------------------------------------------------------
# run_pytest helper
# ---------------------------------------------------------------------------


@pytest.fixture
def suite_root(tmp_path):
    """A checkout root whose pytest.ini names both backends and two other roots."""
    ini = "[pytest]\ntestpaths =\n    autobot-backend\n    autobot-slm-backend\n    repo_tests\n    tools\n"
    (tmp_path / "pytest.ini").write_text(ini, encoding="utf-8")
    return tmp_path


def _done(returncode: int, stdout: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr="")


class TestRunPytest:
    def test_returns_true_on_zero_exit(self, suite_root):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="1 passed", stderr="")
            passed, output = tfr.run_pytest(suite_root)
        assert passed is True
        assert "1 passed" in output

    def test_returns_false_on_nonzero_exit(self, suite_root):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="FAILED", stderr="AssertionError")
            passed, output = tfr.run_pytest(suite_root)
        assert passed is False
        assert "FAILED" in output

    def test_passes_test_path_when_given(self, tmp_path):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            tfr.run_pytest(tmp_path, "tests/test_foo.py")
            cmd = mock_run.call_args[0][0]
        assert "tests/test_foo.py" in cmd

    def test_omits_test_path_when_not_given(self, suite_root):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            tfr.run_pytest(suite_root)
            cmd = mock_run.call_args[0][0]
        assert not any(c.endswith(".py") for c in cmd if "pytest" not in c)


class TestFullSuite:
    def test_each_backend_runs_apart_from_the_other_and_from_the_rest(self, suite_root):
        with patch("subprocess.run", return_value=_done(0)) as mock_run:
            tfr.run_pytest_baseline(suite_root)
        roots = [call.args[0][call.args[0].index("--tb=no") + 1 :] for call in mock_run.call_args_list]
        assert roots == [["autobot-backend"], ["autobot-slm-backend"], ["repo_tests", "tools"]]

    def test_failures_and_errors_of_every_run_are_joined(self, suite_root):
        runs = [_done(1, "FAILED a.py::test_a - x"), _done(1, "ERROR b.py::test_b - y"), _done(5)]
        with patch("subprocess.run", side_effect=runs):
            assert tfr.run_pytest_baseline(suite_root) == {"a.py::test_a", "b.py::test_b"}

    def test_a_failure_in_the_second_tree_is_a_regression(self, suite_root):
        runs = [_done(0), _done(1, "FAILED b.py::test_b - y"), _done(0)]
        with patch("subprocess.run", side_effect=runs):
            regressed, _ = tfr.has_new_failures(suite_root, set())
        assert regressed is True

    @pytest.mark.parametrize(
        "broken",
        [(2, "Interrupted: 1 error during collection"), (4, "usage error"), (1, "___ ERROR collecting a.py ___")],
        ids=["interrupted", "usage", "collection-under-x"],
    )
    def test_a_run_with_no_verdict_raises_with_its_output(self, suite_root, broken):
        with patch("subprocess.run", side_effect=[_done(0), _done(*broken), _done(0)]):
            with pytest.raises(tfr.SuiteDidNotRun, match=broken[1]):
                tfr.has_new_failures(suite_root, set())


# ---------------------------------------------------------------------------
# RemediationResult
# ---------------------------------------------------------------------------


class TestRemediationResult:
    def test_success_result(self):
        r = tfr.RemediationResult(
            issue_number=42, success=True, iterations=2, pr_url="https://github.com/mrveiss/AutoBot-AI/pull/99"
        )
        assert r.success
        assert r.iterations == 2
        assert r.pr_url is not None
        assert r.failure_report is None

    def test_failure_result_has_report(self):
        r = tfr.RemediationResult(issue_number=42, success=False, iterations=5, failure_report="Exhausted attempts")
        assert not r.success
        assert "Exhausted" in r.failure_report

    def test_notes_default_to_empty_list(self):
        r = tfr.RemediationResult(issue_number=1, success=False, iterations=0)
        assert r.notes == []


# ---------------------------------------------------------------------------
# dry_run path
# ---------------------------------------------------------------------------


class TestDryRun:
    @pytest.mark.asyncio
    async def test_dry_run_returns_without_creating_worktree(self, capsys):
        issue = {"number": 123, "title": "test bug", "body": "details", "labels": []}
        with patch.object(tfr, "create_worktree") as mock_wt:
            result = await tfr.remediate_issue(issue, dry_run=True)
        mock_wt.assert_not_called()
        assert result.success is False
        assert any("dry-run" in n for n in result.notes)

    @pytest.mark.asyncio
    async def test_dry_run_prints_plan(self, capsys):
        issue = {"number": 456, "title": "another bug", "body": "", "labels": []}
        await tfr.remediate_issue(issue, dry_run=True)
        captured = capsys.readouterr()
        assert "dry-run" in captured.out
        assert "456" in captured.out
