# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No two backend migrations claim one revision id, on this branch or together with ``main`` (#15866).

Migrations are numbered by hand, so two branches can pick the same next number. Each is consistent on its own, git
sees no conflict because the file names differ, and Alembic refuses to build its map once both are on ``main``.

Two migrations with the same PARENT are a different defect, and it has a check already: they make two heads, and
``script_head()`` in ``autobot-backend/tests/migrations/conftest.py`` (the migration matrix) accepts exactly one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests.docker_admin_seed_18729_test import _MIGRATIONS, MIGRATIONS_REACH

from autobot_shared.git_probe import run_git
from autobot_shared.isolated_git import git, make_repo
from tools.lint import _parse_cache as parse_cache

_MAIN = "origin/main"


def revision_of(source: str) -> str | None:
    """The string assigned to module-level ``revision``, annotated or not."""
    for node in parse_cache.parse(source).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(t, ast.Name) and t.id == "revision" for t in targets):
            return ast.literal_eval(node.value)
    return None


def shared_ids(revisions: dict[str, str]) -> dict[str, list[str]]:
    """Revision id -> the files that claim it, for every id claimed more than once."""
    by_id: dict[str, list[str]] = {}
    for path, revision in sorted(revisions.items()):
        by_id.setdefault(revision, []).append(path)
    return {revision: paths for revision, paths in by_id.items() if len(paths) > 1}


def _here() -> dict[str, str]:
    """``{path: id}`` for every migration of this tree; one without an id fails here."""
    found = {
        rel: revision_of((repo_root() / rel).read_text(encoding="utf-8"))
        for rel in MIGRATIONS_REACH.examined(repo_root())
        if not rel.endswith("__init__.py")
    }
    unread = sorted(rel for rel, revision in found.items() if not revision)
    assert not unread, f"no `revision` found in {unread}"
    return found


def _git(root: Path, *args: str) -> str | None:
    out = run_git(args, cwd=root)
    return out.stdout if out.returncode == 0 else None


def new_on_main(root: Path, main: str = _MAIN) -> dict[str, str] | None:
    """``{path: id}`` of the migrations ``main`` got or changed since this branch left it; None if history is short."""
    fork = _git(root, "merge-base", "HEAD", main)
    if fork is None:
        return None
    listings = [_git(root, "ls-tree", ref, f"{_MIGRATIONS}/") for ref in (main, fork.strip())]
    if None in listings:
        return None
    on_main, at_fork = (set(text.splitlines()) for text in listings)  # "mode type blob<TAB>path"
    assert on_main, f"{main} lists no migration: the path is wrong"
    changed = sorted(line.partition("\t")[2] for line in on_main - at_fork)
    added = [path for path in changed if path.endswith(".py") and not path.endswith("__init__.py")]
    return {path: revision_of(_git(root, "show", f"{main}:{path}") or "") or "" for path in added}


def test_no_two_migrations_share_a_revision_id() -> None:
    shared = shared_ids(_here())
    assert not shared, f"#15866: Alembic refuses two files with one id, renumber one of each: {shared}"


def test_no_revision_id_is_taken_on_main_already() -> None:
    added = new_on_main(repo_root())
    if added is None:
        pytest.skip("cannot read main's migrations in this checkout")
    unread = sorted(path for path, revision in added.items() if not revision)
    assert not unread, f"no `revision` read from {_MAIN} in {unread}"
    shared = shared_ids({**_here(), **added})
    assert not shared, f"#15866: main got a migration with the same id since this branch left it: {shared}"


def test_two_files_with_one_id_are_reported_and_a_new_id_is_not() -> None:
    base = {"a.py": "20260906_087", "b.py": "20260906_088"}
    assert shared_ids({**base, "c.py": "20260906_088"}) == {"20260906_088": ["b.py", "c.py"]}
    assert shared_ids({**base, "c.py": "20260906_089"}) == {}


@pytest.mark.parametrize("line", ['revision = "1_2"', 'revision: str = "1_2"'])
def test_both_ways_to_write_the_id_are_read(line: str) -> None:
    assert revision_of(f'"""Revision text."""\n{line}\ndown_revision = "1_1"\n') == "1_2"
    assert revision_of('down_revision = "1_1"\n') is None


def test_an_id_taken_on_main_after_the_fork_is_seen(tmp_path: Path) -> None:
    """Real history: the branch and main each add a file with the same id; neither tree alone shows it."""

    def commit(name: str, revision: str) -> None:
        path = tmp_path / _MIGRATIONS / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'revision = "{revision}"\n', encoding="utf-8")
        git(tmp_path, "add", "--all")
        git(tmp_path, "commit", "--quiet", "-m", name)

    make_repo(tmp_path, default_branch="trunk")
    commit("001_first.py", "1_001")
    git(tmp_path, "switch", "--quiet", "--create", "branch")
    commit("002_mine.py", "1_002")
    assert new_on_main(tmp_path, "trunk") == {}
    git(tmp_path, "switch", "--quiet", "trunk")
    commit("002_theirs.py", "1_002")
    git(tmp_path, "switch", "--quiet", "branch")
    added = new_on_main(tmp_path, "trunk")
    assert added == {f"{_MIGRATIONS}/002_theirs.py": "1_002"}
    mine = {f"{_MIGRATIONS}/002_mine.py": "1_002"}
    assert shared_ids(mine) == {} and shared_ids({**mine, **added}) == {"1_002": sorted([*mine, *added])}
    assert new_on_main(tmp_path, "no-such-ref") is None
    git(tmp_path, "switch", "--quiet", "trunk")
    commit("001_first.py", "1_003")
    git(tmp_path, "switch", "--quiet", "branch")
    assert new_on_main(tmp_path, "trunk")[f"{_MIGRATIONS}/001_first.py"] == "1_003", "a changed id counts as well"
