# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A root-reading test passes from a subdirectory, because it resolves from its own location (#18101 AC5).

A guard that finds the repository by `Path(".")`, `os.getcwd()` or a bare `git rev-parse` answers for wherever
pytest was started, and a run from `autobot-backend/` then reads a different tree and still looks plausible.
`repo_tests._paths.repo_root` anchors on its own file instead. This runs a SMALL selection of the tests that read
the tree through it as a real pytest subprocess with the working directory set below the root, and asserts they
pass. A control shows the harness can tell: a test that reads a cwd-relative file passes in the directory that
holds it and FAILS one level down.

The selection is deliberately small (each run starts a fresh interpreter and the repository's conftest); widen it
by adding a node id to `_SELECTION`, one that reads the tree through `repo_root()`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_TIMEOUT_SECONDS = 600

#: Directories below the root to run from: a component and a nested tool directory.
_SUBDIRECTORIES = ("autobot-backend", "tools/lint")

#: Tests that read the tracked tree and resolve it from their own location.
_SELECTION = (
    "repo_tests/root_constant_single_source_18101_test.py::test_the_top_level_set_comes_from_the_tracked_tree",
    "repo_tests/root_resolver_single_source_18101_test.py::test_the_canonical_definitions_are_not_flagged",
    "repo_tests/root_unswallowed_18101_test.py::test_the_two_swallows_that_were_silent_now_log",
)

#: The only variables the child inherits. Anything else (an `AUTOBOT_PROJECT_ROOT` override, `PYTEST_ADDOPTS`, a
#: hook's `GIT_DIR`) could decide the answer instead of the file's own location.
_INHERITED = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "VIRTUAL_ENV",
    "CI",
    "AUTOBOT_MACHINE_SLOT_HELD",  # a slot the parent already holds must not be queued for again (#20518)
)


def _scrubbed_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in _INHERITED if name in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _pytest_from(cwd: Path, *targets: str) -> subprocess.CompletedProcess[str]:
    """`python -m pytest <targets>` with *cwd* as the working directory and a scrubbed environment."""
    return subprocess.run(  # nosec B603  # fixed argv, sys.executable, no shell
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-header", *targets],
        cwd=cwd,
        env=_scrubbed_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.mark.parametrize("subdirectory", _SUBDIRECTORIES)
def test_root_reading_tests_pass_from_a_subdirectory(subdirectory: str) -> None:
    root = repo_root()
    cwd = root / subdirectory
    assert cwd.is_dir(), f"{subdirectory} is gone; point this control at another directory below the root"
    done = _pytest_from(cwd, *(str(root / node) for node in _SELECTION))
    tail = (done.stdout + done.stderr)[-3000:]
    assert done.returncode == 0, f"#18101 AC5: run from {subdirectory}/ the selection failed:\n{tail}"
    assert f"{len(_SELECTION)} passed" in done.stdout, f"the whole selection must have run and passed:\n{tail}"


def test_the_harness_tells_a_cwd_dependent_test_from_a_location_anchored_one(tmp_path: Path) -> None:
    """Control: a cwd-relative read passes where its file is, and fails one directory down."""
    (tmp_path / "marker.txt").write_text("here", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    probe = tmp_path / "cwd_probe_test.py"
    probe.write_text(
        "from pathlib import Path\n\n\ndef test_reads_by_cwd():\n    assert Path('marker.txt').read_text() == 'here'\n",
        encoding="utf-8",
    )
    assert _pytest_from(tmp_path, str(probe)).returncode == 0, "the probe must pass where its marker is"
    assert (
        _pytest_from(tmp_path / "sub", str(probe)).returncode != 0
    ), "a cwd-relative test must fail from a subdirectory"


def test_the_selection_names_tests_that_exist() -> None:
    for node in _SELECTION:
        path, _, name = node.partition("::")
        assert f"def {name}(" in (repo_root() / path).read_text(encoding="utf-8"), f"{node} is gone"


def test_the_child_environment_carries_no_root_override(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AUTOBOT_PROJECT_ROOT", "PYTEST_ADDOPTS", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.setenv(name, "/nonexistent")
    assert not {"AUTOBOT_PROJECT_ROOT", "PYTEST_ADDOPTS", "GIT_DIR", "GIT_WORK_TREE"} & set(_scrubbed_env())
