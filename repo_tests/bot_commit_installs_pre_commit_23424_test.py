# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every workflow job that commits in the repo checkout installs ``pre-commit`` first (#23424).

A self-hosted runner keeps ``.git/hooks`` between jobs. Where that workspace holds the repo's
pre-commit hook, ``git commit`` exits 1 with "`pre-commit` not found" unless the binary is
installed. The ceiling bot went red daily from 2026-12-17 for exactly that reason. The fix is to
install the tool so the hooks run; ``--no-verify`` is never the answer.

An install counts when it is either ``setup-python-ci`` with ``pre-commit`` in ``extra-packages``
(the #13517 route: a per-job venv on a self-hosted host, #15310) or a ``pip install pre-commit``
step. The second is only safe in an overlay over the shared suite venv; that is enforced once, by
``ci_shared_suite_venv_is_never_mutated_test.py`` (#22943), not here.

A commit inside a fresh clone under ``$RUNNER_TEMP`` (the wiki job) has no repo hooks and is
exempt, because its run step ``cd``s out of the checkout before committing.
"""

import re

import pytest
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

_WORKFLOW_GLOB = ".github/workflows/*.yml"
_COMMIT = re.compile(r"(?<![\w-])git\s+commit\b")
_CD = re.compile(r"^cd\b")
_INTO_RUNNER_TEMP = re.compile(r'^cd\s+"?\$\{?RUNNER_TEMP')
_PIP_PRE_COMMIT = re.compile(r"pip\s+install\b.*(?<![\w-])pre-commit(?![\w-])")
_COMMAND_SEPARATOR = re.compile(r"&&|\|\||;|\n")
_SETUP_PYTHON_CI = "./.github/actions/setup-python-ci"


def _commands(run: str) -> list:
    """The commands of a run block in execution order, shell comments removed."""
    lines = (strip_trailing_comment(line, ("#",), escapes=True) for line in run.splitlines())
    parts = (part.strip() for part in _COMMAND_SEPARATOR.split("\n".join(lines)))
    return [part for part in parts if part]


def _step_events(step: dict) -> list:
    """("install" | "commit", ...) in order. A commit after ``cd`` into $RUNNER_TEMP is outside the checkout."""
    if step.get("uses") == _SETUP_PYTHON_CI:
        packages = str((step.get("with") or {}).get("extra-packages", "")).split()
        return ["install"] if "pre-commit" in packages else []
    events, in_temp = [], False  # each step is a fresh shell, so it starts in the checkout
    for command in _commands(step.get("run") or ""):
        if _CD.search(command):
            in_temp = bool(_INTO_RUNNER_TEMP.search(command))
        elif _PIP_PRE_COMMIT.search(command):
            events.append("install")
        elif _COMMIT.search(command) and not in_temp:
            events.append("commit")
    return events


def jobs_committing_without_pre_commit(workflow: dict) -> list:
    """Job ids with an in-checkout ``git commit`` before any pre-commit install."""
    bad = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        events = [event for step in job.get("steps") or [] for event in _step_events(step)]
        first_install = events.index("install") if "install" in events else len(events)
        if "commit" in events and events.index("commit") < first_install:
            bad.append(job_id)
    return bad


def test_every_committing_job_installs_pre_commit_first():
    workflows = sorted(repo_root().glob(_WORKFLOW_GLOB))
    assert workflows, "no workflows found - the glob measured nothing"
    offenders = {}
    committing = 0
    for path in workflows:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        steps = [s for j in (doc.get("jobs") or {}).values() for s in j.get("steps") or []]
        committing += any("commit" in _step_events(s) for s in steps)
        if bad := jobs_committing_without_pre_commit(doc):
            offenders[path.name] = bad
    assert committing >= 4, f"only {committing} committing workflows found - the matcher measured nothing"
    assert not offenders, f"jobs commit in the checkout before installing pre-commit (#23424): {offenders}"


def _job(*steps: dict) -> dict:
    return {"jobs": {"bot": {"steps": list(steps)}}}


def test_the_matcher_flags_a_bare_commit_and_passes_an_installed_one():
    bare = {"jobs": {"bot": {"steps": [{"run": "git add x\ngit commit -m y"}]}}}
    composite = {"uses": _SETUP_PYTHON_CI, "with": {"extra-packages": "pyyaml pre-commit"}}
    other_extra = {"uses": _SETUP_PYTHON_CI, "with": {"extra-packages": "pre-commit-hooks"}}
    pip_step = {"run": "python -m pip install --quiet pre-commit"}
    commit = bare["jobs"]["bot"]["steps"][0]
    wiki = {"jobs": {"wiki": {"steps": [{"run": 'cd "${RUNNER_TEMP}/wiki-repo"\ngit commit -m w'}]}}}
    assert jobs_committing_without_pre_commit(bare) == ["bot"]
    assert jobs_committing_without_pre_commit(_job(composite, commit)) == []
    assert jobs_committing_without_pre_commit(_job(pip_step, commit)) == []
    assert jobs_committing_without_pre_commit(_job(other_extra, commit)) == ["bot"], "a lookalike package is not it"
    assert jobs_committing_without_pre_commit(_job(commit, composite)) == ["bot"], "an install after the commit"
    assert jobs_committing_without_pre_commit(wiki) == []


def test_the_matcher_reads_each_run_block_in_command_order():
    """Review #23425: a commented install, a commit before an install in one block, or a later ``cd`` all count."""
    commented = _job({"run": "# python -m pip install pre-commit\ngit commit -m y"})
    commit_then_install = _job({"run": "git commit -m y\npython -m pip install pre-commit"})
    install_then_commit = _job({"run": "python -m pip install pre-commit && git commit -m y"})
    cd_after_commit = _job({"run": 'git commit -m y\ncd "${RUNNER_TEMP}/wiki-repo"'})
    cd_back = _job({"run": 'cd "${RUNNER_TEMP}/wiki-repo"\ncd "$GITHUB_WORKSPACE"\ngit commit -m y'})
    temp_one_line = _job({"run": 'cd "$RUNNER_TEMP/w" && git commit -m y'})
    assert jobs_committing_without_pre_commit(commented) == ["bot"], "a commented install is not an install"
    assert jobs_committing_without_pre_commit(commit_then_install) == ["bot"], "the commit came first"
    assert jobs_committing_without_pre_commit(install_then_commit) == []
    assert jobs_committing_without_pre_commit(cd_after_commit) == ["bot"], "a later cd exempts nothing before it"
    assert jobs_committing_without_pre_commit(cd_back) == ["bot"], "back in the checkout before the commit"
    assert jobs_committing_without_pre_commit(temp_one_line) == []
