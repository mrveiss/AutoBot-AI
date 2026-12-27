# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Probe-ladder self-check (#10001): the ladder must stay exact as the chain grows.

The baseline adoption logic AST-extracts ``op.create_table`` /
``op.add_column`` artifacts from every migration. That extraction is only
sound while table names are string literals. These tests fail the moment a
new migration breaks that contract or escapes the ladder — the permanent
guard the mission requires ("if the probe ladder cannot be kept strong,
strict mode must not ship").

No database needed — pure static analysis.
"""

import ast
from pathlib import Path

# A plain submodule import, never importorskip (#20146): the backend conftest stubs a missing `alembic`
# with a MagicMock, so only a submodule import fails when the package is absent, and a failure is a
# collection error that turns the Migration Gate red instead of a skip that keeps it green.
import alembic.script  # noqa: F401

from migrations.baseline import (  # noqa: E402 — after the alembic import by design
    CONSTRAINT_MARKERS,
    INDEX_MARKERS,
    TIMESTAMPTZ_MARKERS,
    TRIGGER_MARKERS,
    Artifacts,
    _script_directory,
    extract_artifacts,
    iter_upgrade_nodes,
)

VERSIONS_DIR = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _count_calls(path: Path, attr: str) -> int:
    """Count op.<attr> calls in the upgrade scope (downgrade excluded)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return sum(
        1
        for node in iter_upgrade_nodes(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attr
    )


def test_every_revision_has_a_ladder_entry():
    """Every revision in the chain is known to the ladder."""
    script = _script_directory()
    artifacts = extract_artifacts(script)
    chain = {sc.revision for sc in script.walk_revisions()}
    assert set(artifacts) == chain
    assert len(chain) >= 59  # sanity: the whole chain was loaded (59 as of 054)


def test_create_table_calls_are_all_literal():
    """AST extraction must see every create_table call.

    A migration creating a table the ladder cannot see would let adoption
    stamp below it and crash the subsequent upgrade with DuplicateTable.
    create_table is therefore strictly literal-only.

    add_column may use helpers (e.g. 011's _add_timestamp_columns) for the
    COLUMN name, but its TABLE name (first positional arg) must still be a
    literal for the ladder to see it at all -- a `_TABLE` module constant
    there is invisible to it (#17125), even though the same constant is fine
    in has_column/has_table/drop_column guard calls elsewhere in the same
    revision. Short of that, the revision must still be observable through
    other artifacts — otherwise the bracket widens silently.
    """
    script = _script_directory()
    artifacts = extract_artifacts(script)
    for sc in script.walk_revisions():
        path = Path(sc.path)
        art = artifacts[sc.revision]
        assert len(art.tables) == _count_calls(path, "create_table"), (
            f"{path.name}: create_table call with a non-literal table name — "
            "the probe ladder cannot see it; use a string literal"
        )
        if len(art.columns) != _count_calls(path, "add_column"):
            observable = (
                art.tables
                or art.columns
                or sc.revision in TIMESTAMPTZ_MARKERS
                or sc.revision in INDEX_MARKERS
                or sc.revision in CONSTRAINT_MARKERS
                or sc.revision in TRIGGER_MARKERS
            )
            assert observable, (
                f"{path.name}: add_column calls the ladder cannot extract AND "
                "no other artifact makes this revision observable — use "
                "literal names or add a structural marker. The extractor "
                "requires op.add_column's FIRST argument to be a string "
                'literal (ast.Constant): a `_TABLE = "..."` module constant '
                "passed there is invisible to it, even though the same "
                "`_TABLE` is fine in has_column/has_table/drop_column guard "
                "calls, which this test does not check (#17125)"
            )


def test_known_anchor_revisions():
    """Spot-check ladder content against hand-verified chain facts."""
    artifacts = extract_artifacts(_script_directory())
    assert "users" in artifacts["001"].tables
    assert "process_runs" in artifacts["20260315_010"].tables
    assert "canvas" in artifacts["20260516_019"].tables
    assert "llc_work_items" in artifacts["20260523_022"].tables
    assert ("agent_wakeup_requests", "merged_count") in artifacts["20260522_021"].columns
    assert ("llc_work_items", "checkout_intent") in artifacts["20260611_054"].columns


def test_observability_coverage():
    """Nearly every revision must be observable (artifacts or type markers).

    Unobservable revisions widen adoption brackets. An unobservable
    *intermediate* revision re-runs on adoption (it must stay
    no-op/idempotent); an unobservable revision forming the contiguous tail up
    to the script head is instead absorbed by the bracket and stamped as head
    (``baseline._advance_through_data_only_tail``), so it does not re-run. If
    this list grows, either add a TIMESTAMPTZ/structural marker for the new
    revision or verify it is safe to re-run and extend the allowlist
    consciously.
    """
    script = _script_directory()
    artifacts = extract_artifacts(script)
    unobservable = {
        rev
        for rev, art in artifacts.items()
        if (
            not art.tables
            and not art.columns
            and rev not in TIMESTAMPTZ_MARKERS
            and rev not in INDEX_MARKERS
            and rev not in CONSTRAINT_MARKERS
            and rev not in TRIGGER_MARKERS
        )
    }
    allowed = {
        "20260525_043",  # guarded enum-value add — idempotent re-run
        "20260526_045",  # agent_runtime_state data migration — idempotent UPDATE
        "20260815_075",  # co_worker_type human->user (#13970) — data-only,
        # idempotent UPDATE: re-running matches nothing
        "20260608_052",  # merge revision — no-op
        "20260623_062",  # RBAC colon->dot reconcile (#10458) — data-only head;
        # absorbed by the data-only tail advance, idempotent if re-run
        "20260630_064",  # llc reviewer cols (UUID) + kb_summary (TEXT) drift fix
        # (#10750) — non-TIMESTAMPTZ cols added via raw ADD COLUMN IF NOT EXISTS,
        # so unparseable; fully idempotent (IF NOT EXISTS + has_table) if re-run
        "20260821_081",  # roles (org_id, name) partial unique index (#14325) —
        # creates only an index, and extract_artifacts observes revisions solely
        # through create_table/add_column, so an index-only revision cannot be
        # observable by construction. Extended consciously, not to silence the
        # guard: upgrade() returns early when the index already exists, so the
        # adoption re-run this allowlist permits is a genuine no-op rather than
        # a "relation already exists" failure.
        "20260906_089",  # llc_agent_budgets (company_id, agent_id) unique (#15812)
        # — swaps one unique constraint for another and creates no table and no
        # column, so extract_artifacts cannot observe it, for the same structural
        # reason as 20260821_081 above. Extended consciously: upgrade() inspects
        # for the composite constraint and returns early when it is already
        # present, so the adoption re-run this permits is a genuine no-op and not
        # a "constraint already exists" failure.
        "20260907_090",  # CEO scope repair (#15892) — data-only: one UPDATE and
        # one DELETE, no DDL at all, so it leaves no schema fingerprint for
        # extract_artifacts to observe. Joining the data-only category already
        # held by 20260526_045, 20260815_075 and 20260623_062 rather than opening
        # a new one; demanding a structural marker here would mean inventing DDL
        # purely to be observable, which is worse than the exemption.
        #
        # Extended consciously, and idempotent by construction rather than by
        # inspection: the DELETE removes exactly the llc_company_ceos rows the
        # UPDATE joins through, so on any re-run the UPDATE's join matches
        # nothing and the DELETE matches nothing. Both statements are also
        # scoped to rows still in the shape the backfill created, so a row edited
        # since is untouched on the first run and every later one.
        "20260928_097",  # workspace-lease path unique among LIVE leases only
        # (#16818) — drops a table-wide UNIQUE constraint and creates a partial
        # unique index in its place. It creates no table and no column, and
        # extract_artifacts observes revisions solely through create_table and
        # add_column, so it cannot be observable by construction. Same structural
        # category as 20260821_081 (index-only) and 20260906_089 (constraint swap)
        # above, not a new one. NOTE for anyone reading the assertion message
        # below: the `_TABLE`-variable hint does not apply here — this revision
        # has no add_column calls at all, so inlining the literal table name
        # would change nothing about its observability.
        #
        # Extended consciously, and idempotent by inspection rather than by
        # construction: upgrade() reads get_unique_constraints before dropping
        # the old constraint and get_indexes before creating the new one, acting
        # in each case only when the first state is still present. It also
        # returns early on a non-postgresql dialect or a missing table. So the
        # adoption re-run this allowlist permits is a genuine no-op rather than a
        # "constraint does not exist" or "relation already exists" failure.
        "20261101_108",  # llc_agent_wiki_entries company FK (#20156): a constraint, which the
        # ladder cannot see; re-run skips an existing constraint, and its orphan count only reads
        "20261101_110",  # approvals pending cleanup-proposal partial unique index (#20234): index-only,
        # the same structural category as 20260821_081; upgrade() returns early when the index exists,
        # so the adoption re-run is a no-op (a duplicate refusal only repeats the first run's message)
        "20261105_111",  # approvals pending chat-session-owner partial unique index (#20030): index-only,
        # the same category as 20261101_110; upgrade() returns early when the index exists
        "20261106_113",  # approvals pending SSH-password-deletion and .env copies-cleanup partial unique
        # indexes (#20046, #20567): index-only, the same category as 20261105_111; upgrade() skips an index
        # that already exists, so the adoption re-run is a no-op
        "20261107_114",  # approvals pending internal-key-realign partial unique index (#20750): index-only,
        # the same category as 20261106_113; upgrade() returns early when the index exists
        "20261118_115",  # approvals pending source-run-record-cleanup partial unique index (#21417): index-only,
        # the same category as 20261107_114; upgrade() returns early when the index exists
    }
    assert unobservable <= allowed, (
        f"new unobservable revisions: {sorted(unobservable - allowed)} — "
        "add a structural marker or consciously extend the allowlist. If "
        "this revision's add_column calls pass the table name as a `_TABLE` "
        "variable rather than the literal string, that is almost always the "
        "cause (#17125) — see test_create_table_calls_are_all_literal"
    )


def test_artifacts_dataclass_shape():
    """extract_artifacts returns immutable artifact tuples."""
    artifacts = extract_artifacts(_script_directory())
    sample = artifacts["001"]
    assert isinstance(sample, Artifacts)
    assert isinstance(sample.tables, tuple)
    assert isinstance(sample.columns, tuple)


def test_a_constraint_only_revision_is_absent_until_its_constraint_exists():
    """#17850: without the marker, adoption stamped head over a database that lacked the secrets unique constraint."""
    from migrations.baseline import DbFacts, applied_status

    rev, (table, constraint) = "20261120_117", CONSTRAINT_MARKERS["20261120_117"][0]
    artifacts = extract_artifacts(_script_directory())
    assert applied_status(rev, artifacts, DbFacts(tables={table})) is False
    assert applied_status(rev, artifacts, DbFacts(tables={table}, constraints={(table, constraint)})) is True
    assert applied_status(rev, artifacts, DbFacts()) is None  # no secrets table: nothing to verify


def test_a_trigger_only_revision_is_absent_until_its_triggers_exist():
    """#22004: otherwise adoption stamps head over a database whose audit rows nothing protects."""
    from autobot_shared.audit_chain_guard import TRIGGERS
    from migrations.baseline import DbFacts, applied_status

    rev, tables = "20261227_141", {"audit_logs", "audit_chain_anchors"}
    assert TRIGGER_MARKERS[rev] == TRIGGERS
    artifacts = extract_artifacts(_script_directory())
    assert applied_status(rev, artifacts, DbFacts(tables=tables)) is False
    assert applied_status(rev, artifacts, DbFacts(tables=tables, triggers=set(TRIGGERS))) is True
    assert applied_status(rev, artifacts, DbFacts(tables=tables, triggers=set(TRIGGERS[:1]))) == "partial"
