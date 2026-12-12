# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python suite's skip allowlist names only skips that still exist (#21359, #22910).

Restored from the pre-board guard lane's guards (``preboard_guard_lane_21359_test.py``): an entry is evidence of
a reviewed skip, so one whose file or reason text is gone, or that has no class, follow-up or reason, is a
defect. The enforcement itself (an unlisted skip makes the run red) is in ``suite_skip_enforcement_test.py``.
"""

from __future__ import annotations

import pytest
import suite_evidence
import suite_skip_allowlist as allow
from repo_tests._paths import repo_root

_ROOT = repo_root()


def test_every_allowlisted_skip_names_a_skip_that_still_exists_and_its_follow_up() -> None:
    assert allow.SKIP_ALLOWLIST, "an empty allowlist: retire this guard together with the last entry"
    outside = [e.file for e in allow.SKIP_ALLOWLIST if e.file.split("/")[0] not in suite_evidence.GUARD_ROOTS]
    assert not outside, f"{outside} are outside the guard roots"
    assert allow.stale_entries(allow.SKIP_ALLOWLIST, _ROOT) == []


def _entry(file: str, **over: str) -> allow.AllowedSkip:
    fields = {
        "reason_prefix": "needs a binary",
        "source_marker": "needs a binary",
        "skip_class": allow.EQUIVALENT_TO_SUITE,
        "follow_up": "by design: nothing to check",
        "why": "nothing to check",
    }
    return allow.AllowedSkip(file, **{**fields, **over})


def test_an_entry_whose_file_or_reason_text_is_gone_fails(tmp_path) -> None:
    (tmp_path / "present_test.py").write_text("skip('needs a binary')\n", encoding="utf-8")
    good = _entry("present_test.py")
    assert allow.stale_entries((good,), tmp_path) == []
    gone_file = _entry("deleted_test.py")
    gone_text = _entry("present_test.py", source_marker="a reason the file no longer holds")
    problems = allow.stale_entries((good, gone_file, gone_text), tmp_path)
    assert [p.split(":")[0] for p in problems] == ["deleted_test.py", "present_test.py"], problems
    assert "no longer exists" in problems[0] and "no longer holds" in problems[1]


@pytest.mark.parametrize(
    "over",
    [
        {"skip_class": "made-up-class"},
        {"follow_up": "soon"},
        {"why": ""},
        {"reason_prefix": ""},
        {"skip_class": allow.COVERED_BY_DEDICATED_STEP, "follow_up": "#1"},
    ],
)
def test_an_entry_with_no_class_follow_up_or_reason_fails(tmp_path, over) -> None:
    (tmp_path / "present_test.py").write_text("skip('needs a binary')\n", encoding="utf-8")
    assert allow.stale_entries((_entry("present_test.py", **over),), tmp_path)


def test_every_dedicated_step_an_entry_names_exists_in_the_python_shard_job() -> None:
    ci = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    steps = {e.why for e in allow.SKIP_ALLOWLIST if e.skip_class == allow.COVERED_BY_DEDICATED_STEP}
    assert steps, "no dedicated-step entry: retire the class together with the last one"
    missing = [step for step in steps if f"- name: {step}" not in ci]
    assert not missing, f"the allowlist leans on ci.yml steps that do not exist: {missing}"
