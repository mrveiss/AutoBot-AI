# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20270101_144: one pending proposal per target for five actions (#22818, #22646, #22655)."""

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from autobot_shared.slm_credential_actions import (
    ACTIONS,
    SLM_SECRET_MIGRATE,
    SLM_SECRET_REMOTE_COPY_REMOVE,
    SLM_SSO_CONFIG_RESEAL,
    batch_id,
    sso_reseal_subject,
)
from migrations.baseline import INDEX_MARKERS
from migrations.pending_unique import pending_where
from models import approval as model
from services.connector_vault_import_action import ACTION as VAULT_IMPORT
from services.connector_vault_import_action import SCOPE, SCOPE_KEY
from services.mcp_token_rekey_action import ACTION as TOKEN_REKEY
from testkit.pending_index_upgrade import (
    approvals_table,
    insert_pending,
    load_revision,
    row_created_at,
    run_upgrade,
    stored_rows,
)

_NAME = "20270101_144_approvals_pending_mcp_rekey_vault_import_and_slm_secrets_unique.py"
_MIGRATE, _REMOVE = SLM_SECRET_MIGRATE.name, SLM_SECRET_REMOTE_COPY_REMOVE.name
_RESEAL = SLM_SSO_CONFIG_RESEAL.name
_ONE_SET, _OTHER_SET = {"node_id": batch_id(["a", "b"])}, {"node_id": batch_id(["a", "c"])}
_IMPORT_ALL = {SCOPE_KEY: SCOPE}
#: (the model's index name, its predicate, the action, the context key it is unique on)
_DECLARED = (
    (model.PENDING_MCP_TOKENS_REKEY_INDEX, model.PENDING_MCP_TOKENS_REKEY_WHERE, TOKEN_REKEY, "scope"),
    (model.PENDING_CONNECTOR_VAULT_IMPORT_INDEX, model.PENDING_CONNECTOR_VAULT_IMPORT_WHERE, VAULT_IMPORT, SCOPE_KEY),
    (model.PENDING_SLM_SECRET_MIGRATE_INDEX, model.PENDING_SLM_SECRET_MIGRATE_WHERE, _MIGRATE, "node_id"),
    (model.PENDING_SLM_REMOTE_COPY_INDEX, model.PENDING_SLM_REMOTE_COPY_WHERE, _REMOVE, "node_id"),
    (model.PENDING_SLM_SSO_RESEAL_INDEX, model.PENDING_SLM_SSO_RESEAL_WHERE, _RESEAL, "node_id"),
)
_TARGETS = [
    (model.PENDING_CONNECTOR_VAULT_IMPORT_INDEX, VAULT_IMPORT, _IMPORT_ALL),
    (model.PENDING_SLM_SECRET_MIGRATE_INDEX, _MIGRATE, _ONE_SET),
    (model.PENDING_SLM_REMOTE_COPY_INDEX, _REMOVE, _ONE_SET),
    (model.PENDING_SLM_SSO_RESEAL_INDEX, _RESEAL, {"node_id": sso_reseal_subject("key-1")}),
]


@pytest.fixture
def conn():
    with approvals_table() as connection:
        yield connection


def _index_expression(name: str) -> str:
    """The expression of the model's index *name*, as PostgreSQL reads it."""
    index = {i.name: i for i in model.Approval.__table__.indexes}[name]
    assert index.unique is True
    [expression] = index.expressions
    compiled = expression.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return str(compiled).replace("approvals.", "").strip("()")


def test_the_revision_follows_143_and_each_index_is_a_baseline_marker() -> None:
    mod = load_revision(_NAME)
    assert (mod.revision, mod.down_revision) == ("20270101_144", "20270101_143")
    assert INDEX_MARKERS["20270101_144"] == tuple(("approvals", index) for index, *_ in _DECLARED)


def test_the_model_declares_what_the_migration_builds() -> None:
    built = load_revision(_NAME)._INDEXES
    assert built == tuple((index, action, (f"(context ->> '{key}')",)) for index, _where, action, key in _DECLARED)
    for index, where, action, key in _DECLARED:
        assert where == pending_where(action)
        assert _index_expression(index) == f"context ->> '{key}'"


def test_every_action_an_slm_proposes_has_its_index() -> None:
    predicates = {str(i.dialect_options["postgresql"]["where"]) for i in model.Approval.__table__.indexes if i.unique}
    assert {pending_where(action) for action in ACTIONS} <= predicates


@pytest.mark.parametrize("index, action, target", _TARGETS)
def test_a_second_pending_proposal_for_the_same_target_is_refused(conn, monkeypatch, index, action, target) -> None:
    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)
    assert predicates[index] == pending_where(action)
    insert_pending(conn, 1, action, **target)
    with pytest.raises(IntegrityError):
        insert_pending(conn, 2, action, **target)


def test_another_key_set_and_the_other_action_still_get_their_own_proposal(conn, monkeypatch) -> None:
    run_upgrade(load_revision(_NAME), conn, monkeypatch)
    targets = [(action, key_set) for action in (_MIGRATE, _REMOVE) for key_set in (_ONE_SET, _OTHER_SET)]
    for row_id, (action, key_set) in enumerate(targets, start=1):
        insert_pending(conn, row_id, action, **key_set)
    assert len(stored_rows(conn)) == 4


@pytest.mark.parametrize("index, action, target", _TARGETS)
def test_old_duplicates_stay_and_only_new_ones_are_stopped(conn, monkeypatch, index, action, target) -> None:
    for row_id in (1, 2, 3):
        insert_pending(conn, row_id, action, **target)
    before = stored_rows(conn)

    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)

    assert stored_rows(conn) == before
    assert predicates[index] == f"{pending_where(action)} AND created_at > TIMESTAMP '{row_created_at(3)}'"
    insert_pending(conn, 4, action, **target)
    with pytest.raises(IntegrityError):
        insert_pending(conn, 5, action, **target)
