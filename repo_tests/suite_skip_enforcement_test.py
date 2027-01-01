# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python suite's skip verdict, fed what the suite really skips (#21359, #22910).

Restored from ``preboard_guard_lane_observed_skips_21359_test.py``, adapted to the shard junit the stack's
``python-suite`` judges. The skip lines below are pytest's ``-rs`` summary of a full suite run (eight shards,
run 43181148822), trimmed to the guard roots and stripped of the runner's timestamp column. The fixture is
data: a line that stops being true is replaced from a newer full run, not edited by hand.

Held here:

* exactly the skips the suite has today are ``success_with_skips``, never ``failure`` and never ``success``;
* one skip nobody listed turns that same run red;
* a listed file skipping for a NEW reason is red;
* a skip of a real-ChromaDB module or a git-history guard is allowlisted ONLY because a dedicated ci.yml step
  runs it and fails on a skip; the same skip with another reason is red.
"""

from __future__ import annotations

import html
import re

import pytest
from repo_tests import _suite_evidence_support as support
from repo_tests._suite_evidence_support import passing, shard

_M = "repo_tests/m_test.py"
_LINE = re.compile(r"SKIPPED \[(?P<count>\d+)\] (?P<file>\S+?):(?P<line>\d+): (?P<reason>.+)")

#: A module-level ``pytest.skip(..., allow_module_level=True)``: junit records a skipped COLLECTOR.
_MODULE_LEVEL = "chromadb is stubbed, not the real library"

#: The skips the allowlist lists that the shards print, as the suite printed them.
_OBSERVED = """
SKIPPED [1] autobot_shared/editable_install_layout_test.py:84: autobot_shared has no pip distribution metadata in this interpreter (a bare checkout on pythonpath/PYTHONPATH, not a real `pip install -e`)
SKIPPED [1] autobot_shared/python_floor_test.py:47: python3.10 not installed
SKIPPED [1] repo_tests/ansible_free_form_args_20693_test.py:28: could not import 'ansible.parsing.splitter': No module named 'ansible.parsing'
SKIPPED [1] tools/lint/check_decorator_order_test.py:224: libcst not installed; install with: pip install libcst
SKIPPED [1] repo_tests/workflow_closed_reference_guard_test.py:207: gh could not resolve the repository slug (no auth/network) — skipping visibly
SKIPPED [1] repo_tests/deployment_script_imports_resolve_test.py:327: got empty parameter set for (entry, issue)
SKIPPED [1] repo_tests/deployment_script_reporting_test.py:146: got empty parameter set for (rel, issue)
SKIPPED [1] repo_tests/dpkg_tests_installed_state_not_knowledge_17387_test.py:324: got empty parameter set for (line)
SKIPPED [1] repo_tests/severity_enum_fork_guard_18098_test.py:411: got empty parameter set for (entry)
SKIPPED [1] repo_tests/request_schema_fields_are_read_15966_test.py:164: StatusUpdate has no tracked unread field
SKIPPED [1] repo_tests/request_schema_fields_are_read_15966_test.py:164: CostEvent has no tracked unread field
SKIPPED [1] repo_tests/pytest_testpaths_cover_every_test_dir_15183_test.py:202: #15476: testpaths does not reach 16 directories holding files pytest would collect.
SKIPPED [1] repo_tests/import_hermeticity_test.py:373: the sweep runs in CI; set AUTOBOT_IMPORT_HERMETICITY_SWEEP=1 to run it locally, one interpreter per module
SKIPPED [1] repo_tests/backup_embeddings_on_real_chroma_19647_test.py:27: chromadb is stubbed, not the real library
SKIPPED [1] repo_tests/chromadb_missing_key_serving_where_18820_test.py:27: chromadb is stubbed, not the real library
SKIPPED [1] repo_tests/knowledge_own_store_23775_test.py:20: chromadb is stubbed, not the real library
SKIPPED [1] scripts/lint_conventions_test.py:379: shallow checkout: the object store cannot answer whether these commits exist
SKIPPED [1] repo_tests/python_filter_covers_its_guards_test.py:384: cannot compare against the base revision, so direction is UNCHECKED: none of ['origin/main', 'main'] resolves in this clone (shallow or detached?)
SKIPPED [1] repo_tests/migration_revisions_unique_15866_test.py:87: cannot read main's migrations in this checkout
"""


def _parsed(block: str) -> list[tuple[str, str]]:
    found = [_LINE.fullmatch(line) for line in block.strip().splitlines()]
    assert all(found), "a fixture line is not a pytest -rs line"
    return [(m["file"], m["reason"]) for m in found]


def _row(file: str, index: int, reason: str) -> str:
    """The junit record of one skip, in the shape the suite's skip produced it."""
    escaped = html.escape(reason)
    if reason == _MODULE_LEVEL:
        module = file[:-3].replace("/", ".")
        text = html.escape(f"('{support.RUNNER_DIR}/{file}', 27, 'Skipped: {reason}')")
        return f'<testcase classname="" name="{module}" file="{file}" time="0.000"><skipped message="collection skipped">{text}</skipped></testcase>'
    return support.skipped(file, f"test_{index}", escaped)


def _verdict(tmp_path, skips: list[tuple[str, str]]):
    rows = passing(_M, 5) + [_row(file, i, reason) for i, (file, reason) in enumerate(skips)]
    return support.verdict(tmp_path, [shard(1, 1, rows)])


def test_exactly_the_skips_the_suite_has_today_are_success_with_skips(tmp_path) -> None:
    observed = _parsed(_OBSERVED)
    result = _verdict(tmp_path, observed)
    assert result["status"] == "success_with_skips", result["problems"]
    assert [s["allowed"] for s in result["skipped_tests"]] == [True] * len(observed)
    classes = result["skip_classes"]
    assert classes == {"covered-by-dedicated-step": 6, "equivalent-to-suite": 13, "unreviewed": 0}
    assert sum(classes.values()) == len(observed) and result["unreviewed_skips"] == 0


def test_one_unlisted_skip_makes_that_same_run_red(tmp_path) -> None:
    extra = ("repo_tests/new_guard_that_needs_a_binary_test.py", "needs a binary nobody reviewed")
    result = _verdict(tmp_path, [*_parsed(_OBSERVED), extra])
    assert result["status"] == "failure" and result["skip_classes"]["unreviewed"] == 1
    assert [s["nodeid"].split("::")[0] for s in result["skipped_tests"] if not s["allowed"]] == [extra[0]]
    assert any(extra[0] in problem for problem in result["problems"])


def test_a_listed_file_skipping_for_a_new_reason_is_red(tmp_path) -> None:
    file = "repo_tests/ansible_free_form_args_20693_test.py"
    result = _verdict(tmp_path, [(file, "could not import 'ansible.parsing.splitter' and also something new")])
    assert result["status"] == "success_with_skips"
    result = _verdict(tmp_path / "new", [(file, "a reason nobody reviewed")])
    assert result["status"] == "failure"


def test_a_chromadb_module_that_cannot_import_the_library_is_red(tmp_path) -> None:
    # The dedicated session fails any skip, and the allowlist lists ONLY the stub reason, not a missing library.
    file = "repo_tests/backup_embeddings_on_real_chroma_19647_test.py"
    reason = "could not import 'chromadb': No module named 'chromadb'"
    assert _verdict(tmp_path, [(file, reason)])["status"] == "failure"


def test_a_skip_outside_the_guard_roots_is_not_judged(tmp_path) -> None:
    # Product trees skip for their own reasons (live services); the invariant is about the guard roots.
    result = _verdict(tmp_path, [("autobot-backend/tests/live_test.py", "needs a live redis")])
    assert result["status"] == "success" and result["skipped"] == 0


@pytest.mark.parametrize("count", [0, 1])
def test_a_clean_run_with_no_skip_is_success_not_success_with_skips(tmp_path, count) -> None:
    result = _verdict(tmp_path, _parsed(_OBSERVED)[:count])
    assert result["status"] == ("success_with_skips" if count else "success")


def test_a_skip_outside_the_guard_roots_is_reported_as_not_run(tmp_path) -> None:
    # #15917: reported, never judged.
    file = "autobot-backend/code_analysis/src/analyzer_test.py"
    missing = "code_analyzer.py's dependency chain unavailable: No module named 'sklearn'"
    result = _verdict(tmp_path, [(file, missing), ("autobot-backend/tests/live_test.py", "needs a live redis")])
    summary = support.EVIDENCE.render_suite_evidence_summary(result)

    assert result["status"] == "success"
    assert result["skipped_outside_roots"] == 2
    assert [s["reason"] for s in result["missing_module_skips"]] == [missing]
    assert "2 test(s) were skipped" in summary and "1 of them on a module" in summary
    assert "analyzer_test" in summary and "live_test" not in summary
