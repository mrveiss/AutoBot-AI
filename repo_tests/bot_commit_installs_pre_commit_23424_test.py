# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every workflow job that commits in the repo checkout installs ``pre-commit`` first (#23424).

A self-hosted runner keeps ``.git/hooks`` between jobs. Where that workspace holds the repo's
pre-commit hook, ``git commit`` exits 1 with "`pre-commit` not found" unless the binary is
installed. The ceiling bot went red daily from 2026-12-17 for exactly that reason. The fix is to
install the tool so the hooks run; ``--no-verify`` is never the answer.

A commit inside a fresh clone under ``$RUNNER_TEMP`` (the wiki job) has no repo hooks and is
exempt, because its run step ``cd``s out of the checkout before committing.
"""

import re

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

WORKFLOW_DIR = repo_root() / ".github" / "workflows"
_COMMIT = re.compile(r"(?<![\w-])git\s+commit\b")
_OUT_OF_CHECKOUT = re.compile(r'cd\s+"?\$\{?RUNNER_TEMP')
_INSTALL = re.compile(r"pip\s+install\b[^\n]*(?<![\w-])pre-commit(?![\w-])")


def _commits_in_checkout(run: str) -> bool:
    return bool(_COMMIT.search(run)) and not _OUT_OF_CHECKOUT.search(run)


def jobs_committing_without_pre_commit(workflow: dict) -> list:
    """Job ids whose first in-checkout ``git commit`` step has no earlier pre-commit install."""
    bad = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        installed = False
        for step in job.get("steps") or []:
            run = step.get("run") or ""
            installed = installed or bool(_INSTALL.search(run))
            if not installed and _commits_in_checkout(run):
                bad.append(job_id)
                break
    return bad


def test_every_committing_job_installs_pre_commit_first():
    workflows = sorted(WORKFLOW_DIR.glob("*.yml"))
    assert workflows, "no workflows found - the glob measured nothing"
    offenders = {}
    committing = 0
    for path in workflows:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        steps = [s for j in (doc.get("jobs") or {}).values() for s in j.get("steps") or []]
        committing += any(_commits_in_checkout(s.get("run") or "") for s in steps)
        if bad := jobs_committing_without_pre_commit(doc):
            offenders[path.name] = bad
    assert committing >= 4, f"only {committing} committing workflows found - the matcher measured nothing"
    assert not offenders, f"jobs commit in the checkout before installing pre-commit (#23424): {offenders}"


def test_the_matcher_flags_a_bare_commit_and_passes_an_installed_one():
    bare = {"jobs": {"bot": {"steps": [{"run": "git add x\ngit commit -m y"}]}}}
    install = {"run": "python -m pip install --quiet pre-commit"}
    fixed = {"jobs": {"bot": {"steps": [install, *bare["jobs"]["bot"]["steps"]]}}}
    wiki = {"jobs": {"wiki": {"steps": [{"run": 'cd "${RUNNER_TEMP}/wiki-repo"\ngit commit -m w'}]}}}
    assert jobs_committing_without_pre_commit(bare) == ["bot"]
    assert jobs_committing_without_pre_commit(fixed) == []
    assert jobs_committing_without_pre_commit(wiki) == []
