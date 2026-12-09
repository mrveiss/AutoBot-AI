#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The skips the python suite's guard-root shards accept, each reviewed against evidence (#21359, #22910).

Restored from the pre-board guard lane that #22910 folded into the stack run: that lane failed on any skip
nobody had reviewed, and the invariant must run somewhere. It now runs in the stack's python-suite
(``suite_evidence.py``), over the tests under the guard roots, from the junit file each shard writes.

An entry joins only with evidence, never by guess: the reason observed in the ``-rs`` summary of the suite's
own shards (run 43181148822, eight shards), and a class:

* ``covered-by-dedicated-step`` -- the shard's shared session skips it on purpose and a dedicated step of the
  python-shard job runs it in its own session and FAILS on any skip: ``ci.yml`` "Run the real-ChromaDB tests
  in their own session" (autobot-backend's conftest leaves a hollow chromadb stub, #19647) and "Run the
  git-history guards with full history" (the shards check out two commits).
* ``equivalent-to-suite`` -- the skip is correct by design, or a guard that skips on every CI run (a defect,
  tracked by #21371, which removes the entry).

``source_marker`` is text that must stay in ``file``; :func:`stale_entries` fails an entry whose file is
gone or whose marker is gone, so a list entry cannot outlive the skip it names. A skip not listed here
makes the stack's python-suite ``red``: add an entry only after reading what the test skips on.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

#: A dedicated step of the python-shard job runs it, in its own session, and fails on a skip.
COVERED_BY_DEDICATED_STEP = "covered-by-dedicated-step"

#: The skip is correct by design, or a guard that skips on every CI run (#21371).
EQUIVALENT_TO_SUITE = "equivalent-to-suite"

SKIP_CLASSES = (COVERED_BY_DEDICATED_STEP, EQUIVALENT_TO_SUITE)

#: Names the ci.yml step that runs the entry's file and fails on a skip (a ``follow_up`` of that class).
DEDICATED_STEP = "ci.yml step: "

#: Removes every entry for a guard that skips on every CI run (tracked: the guard is to run or to fail).
SILENT_GUARD = "#21371"

#: What a follow-up looks like: an issue that removes the entry, or ``by design: <why>``.
BY_DESIGN = "by design: "
FOLLOW_UP_FORM = re.compile(r"#\d+|by design: \S.+|ci\.yml step: \S.+")


class AllowedSkip(NamedTuple):
    """One reviewed skip: where, the start of its reason, the text proving it exists, class, follow-up, why."""

    file: str
    reason_prefix: str
    source_marker: str
    skip_class: str
    follow_up: str
    why: str


def _dedicated(file: str, reason_prefix: str, source_marker: str, step: str) -> AllowedSkip:
    return AllowedSkip(file, reason_prefix, source_marker, COVERED_BY_DEDICATED_STEP, DEDICATED_STEP + step, step)


def _silent(file: str, reason_prefix: str, source_marker: str, why: str) -> AllowedSkip:
    return AllowedSkip(file, reason_prefix, source_marker, EQUIVALENT_TO_SUITE, SILENT_GUARD, why)


def _by_design(file: str, reason_prefix: str, source_marker: str, why: str) -> AllowedSkip:
    return AllowedSkip(file, reason_prefix, source_marker, EQUIVALENT_TO_SUITE, BY_DESIGN + why, why)


_CHROMA_STEP = "Run the real-ChromaDB tests in their own session"
_HISTORY_STEP = "Run the git-history guards with full history"

#: ``covered-by-dedicated-step``. Reasons verbatim from the suite's ``-rs``.
_DEDICATED = (
    *(
        _dedicated(
            f"repo_tests/{name}",
            "chromadb is stubbed, not the real library",
            "chromadb is stubbed, not the real library",
            _CHROMA_STEP,
        )
        for name in (
            "backup_embeddings_on_real_chroma_19647_test.py",
            "chromadb_missing_key_serving_where_18820_test.py",
        )
    ),
    _dedicated(
        "scripts/lint_conventions_test.py",
        "shallow checkout: the object store cannot answer",
        "shallow checkout: the object store cannot answer",
        _HISTORY_STEP,
    ),
    _dedicated(
        "repo_tests/one_serving_predicate_18820_test.py",
        "CI shards are shallow and never fetch origin/main",
        "CI shards are shallow and never fetch",
        _HISTORY_STEP,
    ),
    _dedicated(
        "repo_tests/python_filter_covers_its_guards_test.py",
        "cannot compare against the base revision",
        "cannot compare against the base revision",
        _HISTORY_STEP,
    ),
)

#: ``equivalent-to-suite``, a guard that never runs on the CI runner: a defect (#21371) the suite tolerates
#: because the train's suite skips it identically. Each reason is verbatim from the suite's ``-rs``.
_SILENT_GUARDS = (
    _silent(
        "autobot_shared/editable_install_layout_test.py",
        "autobot_shared has no pip distribution metadata in this interpreter",
        "no pip distribution metadata",
        "CI puts the package on PYTHONPATH instead of pip install -e",
    ),
    _silent(
        "autobot_shared/python_floor_test.py",
        "python3.10 not installed",
        'reason="python3.10 not installed"',
        "the runner has no python3.10",
    ),
    _silent(
        "repo_tests/workflow_closed_reference_guard_test.py",
        "gh could not resolve the repository slug",
        "gh could not resolve the repository slug",
        "no token reaches gh in the test step",
    ),
    _silent(
        "repo_tests/ansible_free_form_args_20693_test.py",
        "could not import 'ansible.parsing.splitter'",
        'importorskip("ansible.parsing.splitter")',
        "the ansible package is not installed",
    ),
    _silent(
        "tools/lint/check_decorator_order_test.py",
        "libcst not installed",
        'reason="libcst not installed; install with: pip install libcst"',
        "the libcst package is not installed",
    ),
)

#: ``equivalent-to-suite``, correct by design. Verbatim from the suite's ``-rs`` (pytest words an empty
#: parametrization ``got empty parameter set for (<argnames>)``, so the marker is the parametrize line).
_BY_DESIGN = (
    # The python-suite shards skip this file (no Postgres 16); the only run that executes it, with none skipped,
    # is the slm-postgres-copy workflow (#22266).
    _by_design(
        "repo_tests/slm_postgres_copy_20639_test.py",
        "needs the Postgres 16 binaries and a non-root user",
        "needs the Postgres 16 binaries and a non-root user",
        why="the shards skip it; the only run that executes it is slm-postgres-copy.yml",
    ),
    _by_design(
        "repo_tests/deployment_script_imports_resolve_test.py",
        "got empty parameter set for (entry, issue)",
        '@pytest.mark.parametrize("entry,issue", sorted(_KNOWN_BROKEN.items()))',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/deployment_script_reporting_test.py",
        "got empty parameter set for (rel, issue)",
        '"rel,issue", sorted(_KNOWN_FABRICATING.items())',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/dpkg_tests_installed_state_not_knowledge_17387_test.py",
        "got empty parameter set for (line)",
        '"line", sorted(_KNOWLEDGE_IS_THE_RIGHT_QUESTION)',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/first_party_imports_resolve_test.py",
        "got empty parameter set for (entry, issue)",
        '"entry,issue", sorted(_KNOWN_BROKEN.items())',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/first_party_symbols_bound_test.py",
        "got empty parameter set for (entry, issue)",
        '"entry,issue", sorted(_KNOWN_BROKEN.items())',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/hard_optional_dependency_declared_test.py",
        "got empty parameter set for (entry, issue)",
        '"entry,issue", sorted(_KNOWN_UNDECLARED.items())',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/infra_script_imports_resolve_test.py",
        "got empty parameter set for (entry, issue)",
        '"entry,issue", sorted(_KNOWN_BROKEN.items())',
        "the exemption list is empty, so no stale-exemption check applies",
    ),
    _by_design(
        "repo_tests/severity_enum_fork_guard_18098_test.py",
        "got empty parameter set for (entry)",
        '"entry", sorted(PENDING_A_WIRE_DECISION)',
        "the pending list is empty, so no stale-entry check applies",
    ),
    _by_design(
        "repo_tests/pytest_testpaths_cover_every_test_dir_15183_test.py",
        "#15476: testpaths does not reach",
        "#15476: testpaths does not reach",
        "a known uncovered ini tracked by #15476",
    ),
    _by_design(
        "repo_tests/import_hermeticity_test.py",
        "the sweep runs in CI; set AUTOBOT_IMPORT_HERMETICITY_SWEEP=1",
        "the sweep runs in CI; set",
        "the per-module sweep runs in its own workflow, one interpreter per module",
    ),
    *(
        _by_design(
            "repo_tests/test_durations_represent_the_tree_17886_test.py",
            f"{name} is not restored (cold Actions cache)",
            "is not restored (cold Actions cache)",
            "the durations files are restored from the Actions cache (#22743); a cold cache skips the freshness check",
        )
        for name in (".test_durations", ".test_durations_slm")
    ),
    _by_design(
        "repo_tests/one_permission_gate_18263_test.py",
        "no pending entries: every second definition is retired",
        "no pending entries: every second definition is retired",
        "the pending list is empty (#18088), so no stale-entry check applies",
    ),
    *(
        _by_design(
            "repo_tests/request_schema_fields_are_read_15966_test.py",
            f"{model} has no tracked unread field",
            "has no tracked unread field",
            "the known-unread ratchet is empty, so no model has a field to re-check",
        )
        for model in ("StatusUpdate", "CostEvent", "CommentBody", "WorkProduct", "HeartbeatReport", "AgentWikiEntryIn")
    ),
)

#: The reviewed skips, grouped by class above.
SKIP_ALLOWLIST: tuple[AllowedSkip, ...] = (*_DEDICATED, *_SILENT_GUARDS, *_BY_DESIGN)


def _entry_problems(entry: AllowedSkip, root: Path) -> list[str]:
    """What is wrong with one entry: its form, its file, its marker."""
    problems = []
    if entry.skip_class not in SKIP_CLASSES:
        problems.append(f"{entry.file}: unknown class {entry.skip_class!r}")
    if not entry.reason_prefix or not FOLLOW_UP_FORM.fullmatch(entry.follow_up) or not entry.why:
        problems.append(f"{entry.file}: needs a reason prefix, a follow-up (#N or 'by design: ...') and a why")
    if entry.skip_class == COVERED_BY_DEDICATED_STEP and not entry.follow_up.startswith(DEDICATED_STEP):
        problems.append(f"{entry.file}: a covered-by-dedicated-step skip names the ci.yml step that runs it")
    path = root / entry.file
    if not path.is_file():
        problems.append(f"{entry.file}: the file no longer exists; delete the entry")
    elif entry.source_marker not in path.read_text(encoding="utf-8"):
        problems.append(f"{entry.file}: no longer holds {entry.source_marker!r}; delete the entry")
    return problems


def stale_entries(allowlist: tuple[AllowedSkip, ...], root: Path) -> list[str]:
    """Every problem with *allowlist* read against the tree at *root*; empty when each entry still names a skip."""
    return [problem for entry in allowlist for problem in _entry_problems(entry, root)]
