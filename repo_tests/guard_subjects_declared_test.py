# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every ``SUBJECTS`` declaration in ``repo_tests`` is one the module's own words support (#22586, #22584).

A module that declares a subject says "a change outside this component cannot affect me". That is only
believable when the module (and every ``repo_tests`` helper it imports) names no other component and does not
walk the repository from a root. The rules live in ``pipeline-scripts/guard_subjects.py``; this sweeps the
real tree against them, with a floor on the modules parsed so an empty sweep cannot pass.
"""

from __future__ import annotations

import sys

from repo_tests._paths import repo_root

sys.path.insert(0, str(repo_root() / "pipeline-scripts"))

import guard_subjects as gs  # noqa: E402

_MIN_MODULES_PARSED = 800
_MIN_DECLARED = 13  # 14 before #23575 deleted frontend_ts_delta_status_file_validation_test.py, the one declaration lost


def test_every_declaration_is_supported_by_what_the_module_reads():
    problems: dict[str, list[str]] = {}
    declared = parsed = 0
    for path in gs.guard_modules(repo_root()):
        source = path.read_text(encoding="utf-8")
        parsed += 1
        if gs.parse_subjects(source) is None:
            continue
        declared += 1
        found = gs.declaration_problems(repo_root(), source)
        if found:
            problems[path.relative_to(repo_root()).as_posix()] = found
    assert parsed >= _MIN_MODULES_PARSED, f"swept {parsed} modules"
    assert declared >= _MIN_DECLARED, f"only {declared} declarations found"
    assert not problems, problems
