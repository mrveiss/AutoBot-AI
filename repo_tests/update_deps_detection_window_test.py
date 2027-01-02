# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Dependency change detection must span the whole deployment (#15430).

`update-all-nodes.yml` decides whether to run `npm ci` / `pip install` by
diffing the tree for manifest changes. It used to diff ``HEAD~1..HEAD`` — a
one-commit window — while a deploy moves the installed tree from
``.deployed_commit`` to HEAD, which is usually many commits.

That mismatch took `/slm/` down. The `package.json` bump was **11 commits**
behind HEAD, so the one-commit window saw no manifest change, `npm ci` was
skipped, and the build ran against a `node_modules` that no longer satisfied
`package.json`. The build failed, vite had already emptied `dist/`, and nginx
answered 403 for every path under `/slm/`.

The failure mode is timing-shaped, which is what made it look like a race: the
same commit deploys cleanly when it happens to be HEAD and breaks silently the
moment anything lands on top of it.

These tests read the playbook as data. They cannot run ansible; one runs the
diff commands over a throwaway repository and renders the flag expressions with
plain jinja2, and the rest assert the two properties that made the outage possible:

* the diff base is the deployed commit, not a fixed offset from HEAD;
* an unknown base installs rather than skips.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, isolated_git_env, make_repo

yaml = pytest.importorskip("yaml")
jinja2_native = pytest.importorskip("jinja2.nativetypes")

_REPO_ROOT = repo_root()
_PLAYBOOK = _REPO_ROOT / "autobot-slm-backend" / "ansible" / "playbooks" / "update-all-nodes.yml"


def _text() -> str:
    return _PLAYBOOK.read_text(encoding="utf-8")


def _tasks() -> list[dict]:
    document = yaml.safe_load(_text())
    found: list[dict] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if "name" in node and any(k for k in node if k != "name"):
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document)
    return found


def test_the_playbook_this_guard_reads_is_present() -> None:
    assert _PLAYBOOK.is_file(), f"{_PLAYBOOK} is missing — this guard is pinned to the wrong path"
    assert len(_tasks()) > 50, "the playbook parsed to too few tasks — the walk is not reaching it"


def test_dependency_diffs_do_not_use_a_fixed_offset_from_head() -> None:
    """`HEAD~1..HEAD` cannot see a bump merged before the last commit."""
    offenders = [
        line.strip()
        for line in _text().splitlines()
        if re.search(r"diff --name-only", line) or re.search(r"prev_commit\.stdout", line)
    ]
    fixed_offset = [line for line in offenders if "prev_commit" in line or "HEAD~" in line]

    assert not fixed_offset, (
        "dependency diff still uses a fixed offset from HEAD (#15430); it must diff from the "
        "deployed commit, which is the span the sync actually applies:\n  " + "\n  ".join(fixed_offset)
    )


def test_dependency_diffs_are_based_on_the_deployed_commit() -> None:
    text = _text()

    assert "deps_diff_base" in text, "no deps_diff_base fact — the diff has no deployment-spanning base"
    assert ".deployed_commit" in text, "the diff base is not read from the .deployed_commit marker"

    diff_lines = [line for line in text.splitlines() if "diff --name-only" in line]
    assert diff_lines, "no dependency diff found at all — this guard is asserting nothing"

    # The base is on the line after `diff --name-only` in these folded scalars.
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "diff --name-only" in line:
            base_line = lines[index + 1]
            assert (
                "deps_diff_base" in base_line
            ), f"dependency diff at line {index + 1} does not use deps_diff_base: {base_line.strip()}"


def test_an_unknown_deployed_commit_installs_rather_than_skips() -> None:
    """Skipping an install is what takes a service down; a redundant one costs time.

    When the marker is missing, unreadable or blank there is no way to prove
    what is installed, so the flags must not resolve to "nothing changed".
    """
    tasks = {task["name"]: task for task in _tasks() if isinstance(task.get("name"), str)}

    flag_task = next(
        (task for name, task in tasks.items() if "Set dependency change flags" in name),
        None,
    )
    assert flag_task is not None, "no dependency-flag task found"

    facts = flag_task.get("set_fact", {})
    for flag in ("python_deps_changed", "node_deps_changed"):
        expression = str(facts.get(flag, ""))
        assert expression, f"{flag} is not set"
        assert "deps_diff_base" in expression and "length == 0" in expression, (
            f"{flag} does not fall back to True when the deployed commit is unknown (#15430): " f"{expression}"
        )


def test_an_already_drifted_install_is_detected_without_a_manifest_change() -> None:
    """A commit diff cannot see an install that is already stale (#15430).

    The host that went down is exactly that case: the bump sits *behind* the
    deployed commit, so no future span will contain it and the build would fail
    on every subsequent deploy. `npm ls` exits non-zero when node_modules does
    not satisfy package.json — the invariant that actually matters — so the
    flag must consider it too, not only the diff.
    """
    tasks = {t["name"]: t for t in _tasks() if isinstance(t.get("name"), str)}

    assert any("installed node tree" in name for name in tasks), (
        "nothing checks whether the installed tree satisfies package.json, so a host that has "
        "already drifted can never recover on its own (#15430)"
    )

    flag_task = next((t for n, t in tasks.items() if "Set dependency change flags" in n), None)
    assert flag_task is not None
    expression = str(flag_task.get("set_fact", {}).get("node_deps_changed", ""))
    assert "node_tree_check" in expression, (
        "node_deps_changed ignores the installed-tree check, so it still only answers "
        f"'did a manifest change in this span': {expression}"
    )


def _commit(repo: Path, message: str, *files: str) -> str:
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(message, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _flags_for(repo: Path, deployed: str) -> dict[str, bool]:
    """Both flags as the playbook computes them for a host at *deployed*, with nothing drifted on disk."""
    tasks = {t["name"]: t for t in _tasks() if isinstance(t.get("name"), str)}
    env = jinja2_native.NativeEnvironment()
    env.filters["bool"] = bool
    facts: dict = {"git_repo_root": str(repo), "deps_diff_base": deployed}
    facts["node_tree_check"] = {"rc": 0}
    facts["python_tree_check"] = {"stdout": ""}
    for register, label in (("python_deps_diff", "Python"), ("node_deps_diff", "Node.js")):
        command = env.from_string(tasks[f"[PRE-FLIGHT] Check if {label} deps changed"]["shell"]).render(**facts)
        done = subprocess.run(  # nosec B602  # the playbook's own command over a throwaway repo
            command, shell=True, capture_output=True, text=True, check=True, env=isolated_git_env()
        )
        facts[register] = {"stdout": done.stdout.strip()}
    expressions = tasks["[PRE-FLIGHT] Set dependency change flags"]["set_fact"]
    return {name: env.from_string(value).render(**facts) for name, value in expressions.items()}


def test_a_manifest_changed_before_the_last_commit_sets_both_flags(tmp_path: Path) -> None:
    """#15430: the bump sits behind HEAD, where a one-commit window cannot see it."""
    repo = make_repo(tmp_path / "repo")
    manifests = ("autobot-backend/requirements.txt", "autobot-slm-frontend/package.json")
    deployed = _commit(repo, "deployed", *manifests)
    _commit(repo, "bump", *manifests)
    _commit(repo, "later work", "notes.txt")

    assert git(repo, "diff", "--name-only", "HEAD~1", "HEAD").stdout.split() == ["notes.txt"]
    assert _flags_for(repo, deployed) == {"python_deps_changed": True, "node_deps_changed": True}
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _flags_for(repo, head) == {"python_deps_changed": False, "node_deps_changed": False}


def _staged_publish_tasks() -> tuple[Path, list[dict]]:
    """The task file this playbook delegates its frontend publish to (#15557).

    The staged build used to be spelled out in update-all-nodes.yml, and three
    other entry points carried an unstaged copy of the same step. #15557 moved
    the logic into a shared task file and pointed all four at it, so this guard
    follows the include rather than asserting on the playbook's own text — the
    property is where the logic is, not where it used to be. The include target
    is resolved from the playbook, so renaming the shared file fails here too.
    """
    included = [
        task[key]
        for task in _tasks()
        for key in ("ansible.builtin.include_tasks", "include_tasks")
        if isinstance(task.get(key), str) and "build_publish_slm_frontend" in task[key]
    ]
    # #16970 (#17133 review): a second, separate include_tasks call site was
    # added for the user-frontend's own staged publish (a distinct play, same
    # shared mechanism) -- so the count is no longer 1, but every call site
    # still resolves to the SAME shared file, which is the actual property:
    # the build logic lives in exactly one place, however many plays use it.
    resolved_targets = {(_PLAYBOOK.parent / target).resolve() for target in included}
    assert included, "update-all-nodes.yml no longer delegates any SLM frontend build to a shared task file"
    assert len(resolved_targets) == 1, (
        "update-all-nodes.yml's frontend build call sites no longer share ONE task file "
        f"(resolved to {sorted(str(p) for p in resolved_targets)}) — a build outside the shared "
        "staged publish can empty the served dist/ (#15430, #15557)"
    )
    shared = next(iter(resolved_targets))
    assert shared.is_file(), f"the shared staged-publish task file is missing: {shared}"
    document = yaml.safe_load(shared.read_text(encoding="utf-8"))
    return shared, list(_flatten_blocks(document))


def _flatten_blocks(tasks):
    """Yield every task, descending into block/rescue/always (the publish runs inside a lock block, #22819)."""
    for task in tasks:
        if not isinstance(task, dict):
            continue
        yield task
        for key in ("block", "rescue", "always"):
            if isinstance(task.get(key), list):
                yield from _flatten_blocks(task[key])


def test_a_failed_frontend_build_cannot_publish_an_empty_bundle() -> None:
    """The outage was a failed build leaving dist/ empty behind nginx."""
    shared, tasks = _staged_publish_tasks()

    # #15610 renamed the directory the build writes into: it used to be the
    # single `dist.staging`, it is now this build's own `dist-<build id>`. The
    # property is unchanged and is what is asserted — the build never targets
    # what nginx is serving, because vite empties its outDir before writing.
    build_cmds = []
    for task in tasks:
        for key in ("ansible.builtin.command", "command"):
            args = task.get(key)
            if isinstance(args, dict) and isinstance(args.get("cmd"), str) and "build:slm" in args["cmd"]:
                build_cmds.append(args["cmd"])
    assert len(build_cmds) == 1, f"expected exactly one SLM frontend build command, found {build_cmds!r}"
    assert "--outDir dist-{{ " in build_cmds[0], (
        "the frontend build no longer writes into a per-build directory (#15430, #15610) — "
        f"a build that targets the served path empties it and every /slm/ path answers 403: {build_cmds[0]!r}"
    )
    assert "--outDir current" not in build_cmds[0], "the build targets the served pointer itself"

    names = [task["name"] for task in tasks if isinstance(task.get("name"), str)]
    assert len(names) >= 5, (
        f"the shared staged publish carries only {len(names)} named tasks — build id, seed, build, "
        "failure gate, entrypoint check, refusal, read-before-flip, flip, previous and prune are "
        "ten steps, so the extraction collapsed"
    )
    assert any("no index.html" in name for name in names), "nothing refuses to publish a bundle without an index.html"
    assert any("build failed" in name for name in names), "a failed build does not fail the play with its own stderr"
