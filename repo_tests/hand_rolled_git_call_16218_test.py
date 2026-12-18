# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Production code starts git through `autobot_shared.git_probe`, not a hand-rolled spawn (#16218).

`run_git` / `start_git` scrub every `GIT_*` variable (an inherited `GIT_CONFIG_*` can set
`core.sshCommand`, which git executes) and apply a default timeout. #15783 closed with nine files still
on `subprocess.run(["git", ...])`; this guard stops a new one landing. The existing spawns are frozen
per file in `hand_rolled_git_baseline_16218.py`, which may only shrink. Detector and its KNOWN GAPS:
`_hand_rolled_git_detect.py`. Tests are out of scope (`check_git_write_env_scrubbed`, #15246).
"""

from __future__ import annotations

import tokenize
from pathlib import Path

import pytest
from repo_tests._hand_rolled_git_detect import CANONICAL_HOME, count_git_spawns
from repo_tests._isolated_git_detect import is_skipped  # the one skip rule (#18972)
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_file_present, base_table, raised_entries
from repo_tests._reach import declare
from repo_tests.hand_rolled_git_baseline_16218 import BASELINE

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths


def _production_files(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []
    return [r for r in tracked if not is_test_filename(r, include_js=False) and not is_skipped(r)]


def _all_python(root: Path) -> int:
    try:
        return len(tracked_paths(root, "*.py"))
    except EmptyEnumeration:
        return 0


#: Every top-level tree (or root file) that holds a tracked production `.py`; the discovery is repo-wide, so the
#: scope is the whole checkout and `verify_scope` fails when a tree gains or loses its last production file.
_ROOTS = (
    ".claude/",
    ".github/",
    "autobot-backend/",
    "autobot-browser-worker/",
    "autobot-frontend/",
    "autobot-infrastructure/",
    "autobot-npu-worker/",
    "autobot-slm-backend/",
    "autobot-slm-frontend/",
    "autobot-tts-worker/",
    "autobot_shared/",
    "data/",
    "debug/",
    "docker/",
    "docs/",
    "libs/",
    "main.py",
    "pipeline-scripts/",
    "plugins/",
    "repo_tests/",
    "scripts/",
    "site/",
    "tools/",
    "verify_causal_extractor.py",
)

#: Measured 2026-12-14: 4802 production files of 9544 tracked `.py` (0.50); 0.40 leaves room for the
#: test suite to grow faster than the source without the sweep reading as narrower.
REACH = declare(
    "hand-rolled-git",
    discover=_production_files,
    roots=_ROOTS,
    reference=_all_python,
    min_fraction=0.40,
    what="production python files",
)


def load_source(path: Path) -> str:
    """The file's text decoded as Python itself decodes it (PEP 263 coding cookie, BOM), not assumed UTF-8."""
    with tokenize.open(path) as handle:
        return handle.read()


def scan(root: Path, rels) -> tuple[dict[str, int], int, list[str]]:
    """``(spawn count per file, files read, one line per file that could not be read or parsed)``."""
    found, read, unreadable = {}, 0, []
    for rel in rels:
        if rel == CANONICAL_HOME:
            read += 1
            continue
        try:
            count = count_git_spawns(load_source(root / rel), strict=True)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            unreadable.append(f"{rel}: {type(exc).__name__}: {exc}")
            continue
        read += 1
        if count:
            found[rel] = count
    return found, read, unreadable


def measure(root: Path) -> dict[str, int]:
    """Spawn count per file; a file that cannot be read or parsed fails the sweep by name, never silently."""
    found, read, unreadable = scan(root, REACH.examined(root))
    assert not unreadable, "files the git-spawn sweep could not read or parse:\n  " + "\n  ".join(unreadable)
    REACH.completed(read, root)
    return found


def violations(now: dict[str, int], baseline: dict[str, int]) -> list[str]:
    """Files over their frozen count (or unlisted), and entries that no longer match."""
    over = [
        f"{k}: {v} spawn(s), baseline {baseline.get(k, 0)}" for k, v in sorted(now.items()) if v > baseline.get(k, 0)
    ]
    stale = [
        f"{k}: baseline {b}, now {now.get(k, 0)} (lower or delete)"
        for k, b in sorted(baseline.items())
        if now.get(k, 0) < b
    ]
    return over + stale


def test_no_new_hand_rolled_git_spawn_in_production_code() -> None:
    found = violations(measure(repo_root()), BASELINE)
    assert not found, (
        "A production file spawns `git` without `autobot_shared.git_probe.run_git`/`start_git` "
        "(no GIT_* scrub, no timeout):\n  " + "\n  ".join(found) + "\nCall `run_git`; do NOT raise the baseline."
    )


def test_the_baseline_was_not_raised_against_the_base() -> None:
    this = ("repo_tests/hand_rolled_git_baseline_16218.py",)
    if not base_file_present(repo_root(), this):
        return  # the baseline is new at this base; nothing to compare against yet
    raised = raised_entries(BASELINE, base_table(repo_root(), this, "BASELINE"))
    assert not raised, f"BASELINE rose against the base (#16218); it only goes down: {raised}"


def test_the_canonical_home_and_the_nine_files_are_not_baselined() -> None:
    assert CANONICAL_HOME not in BASELINE
    converted = (
        "autobot-backend/api/analytics_precommit.py",
        "autobot-backend/code_intelligence/code_evolution_miner.py",
        "autobot-backend/services/knowledge/code_indexer.py",
        "autobot-backend/services/task_workspace.py",
        "autobot-backend/skills/promoter.py",
        "autobot-backend/utils/branch_metrics.py",
        "autobot-backend/api/git_mcp.py",
        "autobot-backend/agents/kb_librarian/librarian.py",
        "autobot-slm-backend/services/git_tracker.py",
    )
    assert not set(converted) & BASELINE.keys()


_SUBPROCESS_RUN = "import subprocess\nsubprocess.run(['git', 'fetch'])\n"
_POPEN = "import subprocess\nsubprocess.Popen(['git', 'pull'])\n"
_CHECK_OUTPUT = "import subprocess as sp\nsp.check_output(['git', 'ls-remote', 'o'])\n"
_FROM_IMPORT = "from subprocess import run\nrun(['git', 'push'])\n"
_ASYNC_EXEC = "import asyncio\nasyncio.create_subprocess_exec('git', 'fetch')\n"
_ASYNC_SUBMODULE_IMPORT = (
    "from asyncio.subprocess import create_subprocess_exec\ncreate_subprocess_exec('git', 'fetch')\n"
)
_ASYNC_SUBMODULE_OTHER = (
    "from asyncio.subprocess import PIPE\nfrom asyncio.subprocess import Process\nPIPE('git', 'fetch')\n"
)
_ARGS_KEYWORD = "import subprocess\nsubprocess.run(args=['git', 'status'])\n"
_RUN_GIT = "from autobot_shared.git_probe import run_git\nrun_git(['fetch'])\n"
_NOT_GIT = "import subprocess\nsubprocess.run(['terraform', 'init'])\n"
_MENTION = 'import subprocess\n"""Calls subprocess.run(["git", "x"])."""\nprint("git fetch")\nsubprocess.run(["ls"])\n'
_CONCAT_GIT = "import subprocess\nsubprocess.run(['git'] + ['fetch'])\n"
_ALIAS_IMPORT_GIT = "import asyncio.subprocess as sp\nsp.create_subprocess_exec('git', 'status')\n"
_ALIAS_IMPORT_OTHER = "import asyncio.subprocess as sp\nsp.create_subprocess_exec('ls', 'git')\n"
_ALIAS_FROM_GIT = "from asyncio import subprocess as sp\nsp.create_subprocess_exec('git', 'status')\n"
_ALIAS_FROM_OTHER = "from asyncio import subprocess as sp\nsp.create_subprocess_exec('ls', 'git')\n"
_QUALIFIED_GIT = "import asyncio.subprocess\nasyncio.subprocess.create_subprocess_exec('git', 'status')\n"
_QUALIFIED_OTHER = "import asyncio.subprocess\nasyncio.subprocess.create_subprocess_exec('ls', 'git')\n"
_QUALIFIED_ALIAS_GIT = (
    "import asyncio.subprocess\nimport asyncio as aio\n" "aio.subprocess.create_subprocess_exec('git', 'status')\n"
)
_QUALIFIED_ALIAS_SHELL = (
    "import asyncio.subprocess\nimport asyncio as aio\n" "aio.subprocess.create_subprocess_shell('git status')\n"
)
_QUALIFIED_ALIAS_OTHER = (
    "import asyncio.subprocess\nimport asyncio as aio\n" "aio.subprocess.create_subprocess_exec('ls', 'git')\n"
)
_CONCAT_GIT_TUPLE_CHAIN = "import subprocess\nsubprocess.run(('git',) + ['-C', d] + ['fetch'])\n"
_CONCAT_NOT_GIT = "import subprocess\nsubprocess.run(['terraform'] + ['git'])\n"
_CONCAT_TAIL_ONLY = "import subprocess\nsubprocess.run(rest + ['git'])\n"
_FOREIGN_RUN = "import requests\nrequests.run(['git', 'x'])\nclass S:\n    def run(self, a): ...\nS().run(['git'])\n"


def test_detector_flags_each_spawn_shape() -> None:
    for source in (
        _SUBPROCESS_RUN,
        _POPEN,
        _CHECK_OUTPUT,
        _FROM_IMPORT,
        _ASYNC_EXEC,
        _ASYNC_SUBMODULE_IMPORT,
        _ARGS_KEYWORD,
        _CONCAT_GIT,
        _CONCAT_GIT_TUPLE_CHAIN,
        _ALIAS_IMPORT_GIT,
        _ALIAS_FROM_GIT,
        _QUALIFIED_GIT,
        _QUALIFIED_ALIAS_GIT,
        _QUALIFIED_ALIAS_SHELL,
    ):
        assert count_git_spawns(source) == 1, source


def test_detector_leaves_alone_what_is_not_a_hand_rolled_spawn() -> None:
    for source in (
        _RUN_GIT,
        _NOT_GIT,
        _ASYNC_SUBMODULE_OTHER,
        _MENTION,
        _FOREIGN_RUN,
        _CONCAT_NOT_GIT,
        _CONCAT_TAIL_ONLY,
        _ALIAS_IMPORT_OTHER,
        _ALIAS_FROM_OTHER,
        _QUALIFIED_OTHER,
        _QUALIFIED_ALIAS_OTHER,
        "def (:\n",
    ):
        assert count_git_spawns(source) == 0, source


def test_violations_flag_a_new_file_a_rise_and_a_stale_row() -> None:
    assert violations({"a.py": 1}, {})  # a new offender
    assert violations({"a.py": 2}, {"a.py": 1})  # over its count
    assert violations({"a.py": 1}, {"a.py": 2})  # under: lower it
    assert violations({}, {"a.py": 1})  # migrated: delete the row
    assert not violations({"a.py": 1}, {"a.py": 1})
    assert not violations({}, {})


def test_a_latin1_module_with_a_non_ascii_comment_is_read_and_counted(tmp_path) -> None:
    """Contrast to a UTF-8 read, which rejects it: the coding cookie is honoured and the spawn is counted."""
    module = tmp_path / "m.py"
    module.write_bytes(
        "# coding: latin-1\n# caf\xe9\nimport subprocess\nsubprocess.run(['git', 'fetch'])\n".encode("latin-1")
    )
    assert count_git_spawns(load_source(module), strict=True) == 1


def test_an_unparsable_source_is_an_error_in_strict_mode_and_zero_otherwise() -> None:
    with pytest.raises(SyntaxError):
        count_git_spawns("def (:\n", strict=True)
    assert count_git_spawns("def (:\n") == 0


def test_the_sweep_names_each_file_it_could_not_read(tmp_path) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("def (:\n", encoding="utf-8")
    found, read, unreadable = scan(tmp_path, ["ok.py", "bad.py", "gone.py"])
    assert (found, read) == ({}, 1)
    assert [u.split(":")[0] for u in unreadable] == ["bad.py", "gone.py"]


def test_skipped_directories_match_repo_relative_parts() -> None:
    assert is_skipped("node_modules/x/a.py")
    assert not is_skipped("tools/node_modules_link.py")
