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


def _blobs_at(root: Path, ref: str) -> dict[str, str] | None:
    """``{path: blob}`` of the migrations of *ref*; None if git cannot read *ref*."""
    listing = _git(root, "ls-tree", ref, f"{_MIGRATIONS}/")
    if listing is None:
        return None
    rows = (line.partition("\t") for line in listing.splitlines())  # "mode type blob<TAB>path"
    return {path: meta for meta, _, path in rows if path.endswith(".py") and not path.endswith("__init__.py")}


def _ids(root: Path, blobs: dict[str, str]) -> dict[str, str]:
    """``{path: id}`` for *blobs*, "" for one without an id."""
    return {path: revision_of(_git(root, "show", meta.split()[2]) or "") or "" for path, meta in blobs.items()}


def _renames(root: Path, old: str, new: str) -> list[tuple[str, str]] | None:
    """``(before, after)`` for each migration that *new* holds under another name than *old*, as a merge sees it.

    None if git cannot compare the two.
    """
    listing = _git(root, "diff", "--find-renames", "--diff-filter=R", "--name-status", old, new, "--", _MIGRATIONS)
    if listing is None:
        return None
    return [(before, after) for _, before, after in (line.split("\t") for line in listing.splitlines())]


def merged_with_main(here: dict[str, str], root: Path, main: str = _MAIN) -> dict[str, str] | None:
    """``{path: id}`` as a merge of ``main`` would leave it, from the ids *here*; None if git cannot answer.

    What only ``main`` did to a migration since this branch left it holds: added, removed, renamed or renumbered. If
    both sides gave one file a new id, both ids are kept: git reports that conflict, and either may win.
    """
    fork = _git(root, "merge-base", "HEAD", main)
    at_fork, on_main = (None, None) if fork is None else (_blobs_at(root, fork.strip()), _blobs_at(root, main))
    if at_fork is None or on_main is None:
        return None
    assert on_main, f"{main} lists no migration: the path is wrong"
    old, new = _ids(root, dict(at_fork.items() - on_main.items())), _ids(root, dict(on_main.items() - at_fork.items()))
    renames = _renames(root, fork.strip(), main)
    if renames is None:
        return None
    merged = dict(here)
    for was, now in renames:
        if was in merged and was in old and now in new and now not in merged:  # what this branch did to it moves along
            merged[now], old[now] = merged.pop(was), old.pop(was)
    for path in old.keys() | new.keys():
        before, theirs, ours = old.get(path), new.get(path), merged.get(path)
        if theirs in (before, ours):
            continue
        if ours == before:
            merged.pop(path, None)
        if theirs is not None:
            merged[path if ours == before else f"{path} on main"] = theirs
    return merged


def test_no_two_migrations_share_a_revision_id() -> None:
    shared = shared_ids(_here())
    assert not shared, f"#15866: Alembic refuses two files with one id, renumber one of each: {shared}"


def test_no_revision_id_is_taken_on_main_already() -> None:
    merged = merged_with_main(_here(), repo_root())
    if merged is None:
        pytest.skip("cannot read main's migrations in this checkout")
    unread = sorted(path for path, revision in merged.items() if not revision)
    assert not unread, f"no `revision` read from {_MAIN} in {unread}"
    shared = shared_ids(merged)
    assert not shared, f"#15866: main got a migration with the same id since this branch left it: {shared}"


def test_two_files_with_one_id_are_reported_and_a_new_id_is_not() -> None:
    base = {"a.py": "20260906_087", "b.py": "20260906_088"}
    assert shared_ids({**base, "c.py": "20260906_088"}) == {"20260906_088": ["b.py", "c.py"]}
    assert shared_ids({**base, "c.py": "20260906_089"}) == {}


@pytest.mark.parametrize("line", ['revision = "1_2"', 'revision: str = "1_2"'])
def test_both_ways_to_write_the_id_are_read(line: str) -> None:
    assert revision_of(f'"""Revision text."""\n{line}\ndown_revision = "1_1"\n') == "1_2"
    assert revision_of('down_revision = "1_1"\n') is None


def _commit(root: Path, **ids: str | None) -> None:
    """Write (or, for None, remove) ``<name>.py`` with each id, and commit."""
    for name, revision in ids.items():
        path = root / _MIGRATIONS / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        if revision is None:
            path.unlink()
        else:
            path.write_text(f'revision = "{revision}"\n', encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "-m", "migrations")


@pytest.mark.parametrize(
    ("mine", "theirs", "shared"),
    [
        ({"m2": "1_2"}, {"t2": "1_2"}, {"1_2": ["m2", "t2"]}),
        ({"m2": "1_2"}, {"t3": "1_3"}, {}),
        ({"m2": "1_2"}, {"a": "1_2"}, {"1_2": ["a", "m2"]}),  # main gave an old file the id
        ({"a": "1_2"}, {"t2": "1_2"}, {"1_2": ["a", "t2"]}),  # this branch did
        ({"m2": "1_2"}, {"a": None, "renamed": "1_1"}, {}),
        ({"a": "1_2", "m1": "1_1"}, {"a": None, "renamed": "1_1"}, {}),  # the merge renumbers the renamed file
        ({"a": "1_2"}, {"a": None, "renamed": "1_1", "t2": "1_2"}, {"1_2": ["renamed", "t2"]}),
        ({"a": "1_2", "m1": "1_3"}, {"a": "1_3"}, {"1_3": ["a on main", "m1"]}),  # both did
    ],
    ids=[
        "taken",
        "free",
        "renumbered-there",
        "renumbered-here",
        "renamed-there",
        "renamed-there-renumbered-here",
        "renamed-there-and-taken",
        "renumbered-by-both",
    ],
)
def test_what_main_did_since_the_fork_counts(tmp_path: Path, mine: dict, theirs: dict, shared: dict) -> None:
    """Real history. Neither tree alone has two files with one id."""
    make_repo(tmp_path, default_branch="trunk")
    _commit(tmp_path, a="1_1")
    git(tmp_path, "switch", "--quiet", "--create", "branch")
    _commit(tmp_path, **mine)
    here = _ids(tmp_path, _blobs_at(tmp_path, "HEAD"))
    assert merged_with_main(here, tmp_path, "trunk") == here, "main has done nothing yet"
    git(tmp_path, "switch", "--quiet", "trunk")
    _commit(tmp_path, **theirs)
    git(tmp_path, "switch", "--quiet", "branch")
    assert shared_ids(here) == {} and shared_ids(_ids(tmp_path, _blobs_at(tmp_path, "trunk"))) == {}
    found = shared_ids(merged_with_main(here, tmp_path, "trunk"))
    short = {name: [path.replace(f"{_MIGRATIONS}/", "").replace(".py", "") for path in found[name]] for name in found}
    assert short == shared


def test_a_failed_comparison_is_no_answer_and_not_no_renames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read as "no renames", it would report the renamed file of the case above as a clash (#24231 review)."""
    make_repo(tmp_path, default_branch="trunk")
    _commit(tmp_path, a="1_1")
    here = _ids(tmp_path, _blobs_at(tmp_path, "HEAD"))
    assert merged_with_main(here, tmp_path, "trunk") == here
    answer = _git
    monkeypatch.setitem(globals(), "_git", lambda root, *args: None if args[0] == "diff" else answer(root, *args))
    assert merged_with_main(here, tmp_path, "trunk") is None


def test_a_history_without_main_gives_no_answer(tmp_path: Path) -> None:
    make_repo(tmp_path, default_branch="trunk")
    _commit(tmp_path, a="1_1")
    assert merged_with_main({}, tmp_path, "no-such-ref") is None
