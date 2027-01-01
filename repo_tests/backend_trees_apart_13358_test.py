# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run that reaches both backends stops with an instruction; every run of one of them goes on (#13358)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from repo_tests._paths import repo_root
from repo_tests.backend_trees_apart import BACKEND_TREES, collected_backend_trees, refuse_both_backends

_ROOT = repo_root()


def _config(args: list[str], cwd: Path = _ROOT, ignore: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        known_args_namespace=SimpleNamespace(file_or_dir=args, ignore=ignore),
        invocation_params=SimpleNamespace(dir=cwd),
        rootpath=_ROOT,
        getini=lambda name: {"testpaths": [*BACKEND_TREES, "repo_tests"]}[name],
    )


@pytest.mark.parametrize(
    "args",
    [
        ["autobot-backend/tests/middleware", "autobot-slm-backend/tests"],
        ["autobot-backend/tests/a_test.py::test_x", "autobot-slm-backend"],
        ["."],
        [],
    ],
    ids=["two-directories", "node-id", "root", "bare"],
)
def test_a_run_over_both_backends_is_refused_with_both_folders_named(args: list[str]) -> None:
    with pytest.raises(pytest.UsageError) as refusal:
        refuse_both_backends(_config(args))
    assert "`pytest autobot-backend` and then `pytest autobot-slm-backend`" in str(refusal.value)


@pytest.mark.parametrize(
    "args",
    [
        ["autobot-backend", "autobot_shared", "repo_tests", "tools"],
        ["autobot-slm-backend"],
        ["autobot-slm-backend/tests/api", "repo_tests"],
    ],
    ids=["ci-backend", "ci-slm", "slm-with-guards"],
)
def test_a_run_over_one_backend_goes_on(args: list[str]) -> None:
    refuse_both_backends(_config(args))


def test_a_run_from_inside_one_backend_goes_on() -> None:
    refuse_both_backends(_config([], cwd=_ROOT / "autobot-slm-backend"))


def test_an_ignored_backend_is_not_collected() -> None:
    refuse_both_backends(_config(["."], ignore=["autobot-slm-backend"]))


def test_the_trees_exist_in_this_checkout() -> None:
    assert collected_backend_trees(["."], _ROOT, _ROOT, []) == list(BACKEND_TREES)
    assert all((_ROOT / name / "middleware").is_dir() for name in BACKEND_TREES)
