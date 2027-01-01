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

A job that commits on ``release`` is different (#24167): there the hook runs and refuses, as it should. Such a job
belongs on a GitHub-hosted machine, whose workspace is new and holds no hook.
"""

import re
from fnmatch import fnmatchcase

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
_RELEASE = "release"
_HOSTED_MACHINE = re.compile(r"ubuntu-(latest|\d+\.\d+)")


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


def _starts_on_release(workflow: dict) -> bool:
    """Whether a push to ``release`` starts *workflow*, which then has that branch checked out."""
    triggers = workflow.get("on", workflow.get(True))  # YAML 1.1 reads a bare `on` as true
    if not isinstance(triggers, dict):
        return "push" in ([triggers] if isinstance(triggers, str) else triggers or [])
    if "push" not in triggers:
        return False
    push = triggers["push"] or {}
    if "branches" not in push:
        return "tags" not in push  # no filter at all: every branch
    patterns = push["branches"]
    return any(fnmatchcase(_RELEASE, pattern) for pattern in ([patterns] if isinstance(patterns, str) else patterns))


def _checks_out_release(job: dict) -> bool:
    refs = (str((step.get("with") or {}).get("ref", "")) for step in job.get("steps") or [])
    return any(ref.removeprefix("refs/heads/") == _RELEASE for ref in refs)


def _commits_on_release(workflow: dict) -> dict:
    """The jobs that make a commit in a checkout of ``release``, by id."""
    started = _starts_on_release(workflow)
    return {
        job_id: job
        for job_id, job in (workflow.get("jobs") or {}).items()
        if (started or _checks_out_release(job))
        and any("commit" in _step_events(step) for step in job.get("steps") or [])
    }


def release_commits_on_a_kept_workspace(workflow: dict) -> list:
    """Job ids that commit on ``release`` and are not on a literal GitHub-hosted machine."""
    jobs = _commits_on_release(workflow).items()
    return [job_id for job_id, job in jobs if not _HOSTED_MACHINE.fullmatch(str(job.get("runs-on", "")).strip())]


def test_a_job_that_commits_on_release_starts_from_an_empty_workspace():
    seen, offenders = [], {}
    for path in sorted(repo_root().glob(_WORKFLOW_GLOB)):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        seen += [path.name] if _commits_on_release(doc) else []
        if bad := release_commits_on_a_kept_workspace(doc):
            offenders[path.name] = bad
    assert "release.yml" in seen, "the release job is not recognised - the matcher measured nothing"
    assert not offenders, f"the branch guard refuses these commits on a self-hosted runner (#24167): {offenders}"


@pytest.mark.parametrize(
    ("trigger", "ref", "runs_on", "refused"),
    [
        ({"push": {"branches": ["release"]}}, "", "ubuntu-latest", False),
        ({"push": {"branches": ["release"]}}, "", ["self-hosted", "autobot-heavy"], True),
        ({"push": {"branches": ["release"]}}, "", "${{ vars.HEAVY_RUNNER == 'on' && 'x' || 'ubuntu-latest' }}", True),
        ({"push": {"branches": ["main", "rel*"]}}, "", "self-hosted", True),
        ({"push": None}, "", "self-hosted", True),  # no filter: every branch
        ("push", "", "self-hosted", True),
        ({"push": {"tags": ["v*"]}}, "", "self-hosted", False),
        ({"push": {"branches": ["main"]}}, "", "self-hosted", False),
        ({"schedule": [{"cron": "1 1 * * *"}]}, "release", "self-hosted", True),
    ],
)
def test_the_release_matcher_reads_trigger_checkout_and_runner(trigger, ref, runs_on, refused):
    steps = [{"uses": "actions/checkout@v7", "with": {"ref": ref}}, {"run": "git commit -m x"}]
    job = {"runs-on": runs_on, "steps": steps}
    assert release_commits_on_a_kept_workspace({True: trigger, "jobs": {"bot": job}}) == (["bot"] if refused else [])
