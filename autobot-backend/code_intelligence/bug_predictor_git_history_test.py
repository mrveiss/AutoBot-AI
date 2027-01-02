# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The bug predictor's reading of a repository's Git history (#24591)."""

from autobot_shared.isolated_git import git, make_repo
from code_intelligence.bug_predictor import BugPredictor


def test_bug_history_takes_a_commit_that_names_any_one_keyword(tmp_path):
    repo = make_repo(tmp_path / "repo")
    for message, names in (("Fix the parser", ("a.py", "b.py")), ("BUG in a", ("a.py",)), ("add it", ("c.py",))):
        for name in names:
            with (repo / name).open("a", encoding="utf-8") as handle:
                handle.write(f"# {message}\n")
        git(repo, "add", "--", *names)
        git(repo, "commit", "-q", "-m", message)
    predictor = BugPredictor(project_root=str(repo))

    predictor._build_bug_history_cache()

    messages = {name: [bug["message"] for bug in bugs] for name, bugs in predictor._bug_history_cache.items()}
    assert messages == {"a.py": ["BUG in a", "Fix the parser"], "b.py": ["Fix the parser"]}
