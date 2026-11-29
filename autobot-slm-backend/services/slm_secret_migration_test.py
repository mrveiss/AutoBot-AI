# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Legacy secrets move into the SLM vault only after a human's approval was claimed (#22630, #17038).

ONE approval covers N named keys, an SSO key among them. The approval client is faked at its three calls
(``post_to_queue``, ``claim_at_queue``, ``report``); the vault is the real ``services/slm_vault.py`` and envelope over
in-memory rows (``tests/test_slm_vault_double.py``). The proofs: a proposal names keys and never a value, a
refused claim copies and audits nothing, an approved claim copies every key and audits one ``migrate``
entry per key, the legacy rows are kept, a rerun copies nothing twice, and "applied" is reported only after
the commit succeeded (a same-key race is a 409).
"""

import asyncio
import importlib.util
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from autobot_shared.slm_credential_actions import batch_id

_SLM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SLM_ROOT / "tests"))
import test_slm_vault_double as _slm_double  # noqa: E402

SSO_KEY = f"sso:provider:{uuid.uuid4()}:client_secret"
VALUES = {"hf_token": "legacy-value-0123", SSO_KEY: "legacy-sso-4567"}  # pragma: allowlist secret
KEYS = sorted(VALUES)
APPROVAL = uuid.uuid4()


class _Refused(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def _load(monkeypatch, name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, _SLM_ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def env(monkeypatch):
    double = _slm_double.install(monkeypatch)
    client = types.ModuleType("services.slm_approval_client")
    client.ApprovalRefused = _Refused
    client.post_to_queue, client.claim_at_queue, client.report = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setitem(sys.modules, "services.slm_approval_client", client)
    sso_names = SimpleNamespace(_SECRET_TYPE="sso-credential")  # pragma: allowlist secret -- a type label
    monkeypatch.setitem(sys.modules, "user_management.services.sso_secrets", sso_names)
    resolver = _load(monkeypatch, "services.system_secrets_vault", "services/system_secrets_vault.py")
    monkeypatch.setattr(resolver, "_legacy_get", AsyncMock(side_effect=lambda _s, key: VALUES.get(key)))
    migration = _load(monkeypatch, "_slm_secret_migration_under_test", "services/slm_secret_migration.py")
    session = SimpleNamespace(flush=AsyncMock(), rollback=AsyncMock(), commit=AsyncMock(), delete=AsyncMock())
    return SimpleNamespace(vault=double, migration=migration, client=client, session=session)


def _apply(env, keys=None):
    return asyncio.run(env.migration.apply_migration(env.session, keys or KEYS, APPROVAL, "admin-1"))


def test_a_refused_claim_copies_and_audits_nothing(env):
    env.client.claim_at_queue.side_effect = _Refused(403, "the approval does not authorize this change")
    with pytest.raises(_Refused) as refused:
        _apply(env)
    assert refused.value.status_code == 403
    assert env.vault.names() == [] and env.vault.audit == []


def test_one_approved_claim_copies_every_key_including_the_sso_key_and_audits_each_without_the_value(env):
    result = _apply(env)

    assert result == {"copied": KEYS, "skipped": []}
    assert env.vault.names() == KEYS
    for key, value in VALUES.items():
        assert asyncio.run(env.vault.module.get_secret(None, key)) == value
    assert sorted((e["resource"], e["actor"], e["operation"]) for e in env.vault.audit) == [
        (key, "admin-1", "migrate") for key in KEYS
    ]
    assert not any(value in repr(env.vault.audit) for value in VALUES.values())
    assert (env.vault.rows[SSO_KEY].secret_type, env.vault.rows[SSO_KEY].category) == ("sso-credential", "sso")
    env.client.claim_at_queue.assert_awaited_once()
    assert env.client.claim_at_queue.await_args.args[2] == {"node_id": batch_id(KEYS), "keys": KEYS}


def test_the_legacy_rows_are_kept(env):
    _apply(env)
    env.session.delete.assert_not_awaited()


def test_a_rerun_skips_the_keys_already_in_the_vault_and_spends_no_second_approval(env):
    _apply(env)
    again = _apply(env)

    assert again == {"copied": [], "skipped": KEYS}
    env.client.claim_at_queue.assert_awaited_once()
    assert len(env.vault.audit) == len(KEYS)


def test_applied_is_reported_only_after_the_commit_succeeded(env):
    order: list[str] = []
    env.client.claim_at_queue.side_effect = lambda *a: order.append("claim")
    env.session.commit.side_effect = lambda: order.append("commit")
    env.client.report.side_effect = lambda *a: order.append("report")

    _apply(env)

    assert order == ["claim", "commit", "report"]
    assert env.client.report.await_args.args[3] is True


def test_a_same_key_race_at_commit_is_a_409_and_is_never_reported_applied(env):
    env.session.commit.side_effect = IntegrityError("insert", {}, Exception("duplicate key"))
    with pytest.raises(_Refused) as refused:
        _apply(env)
    assert refused.value.status_code == 409
    env.session.rollback.assert_awaited()
    assert [call.args[3] for call in env.client.report.await_args_list] == [False]


def test_a_same_key_race_at_flush_is_a_409_and_is_never_reported_applied(env):
    env.session.flush.side_effect = IntegrityError("insert", {}, Exception("duplicate key"))
    with pytest.raises(_Refused) as refused:
        _apply(env)
    assert refused.value.status_code == 409
    env.session.rollback.assert_awaited()
    env.session.commit.assert_not_awaited()
    assert [call.args[3] for call in env.client.report.await_args_list] == [False]


def test_a_copy_that_fails_after_the_claim_is_reported_failed_and_needs_a_new_approval(env):
    env.session.commit.side_effect = RuntimeError("db down")
    with pytest.raises(_Refused) as refused:
        _apply(env)
    assert refused.value.status_code == 500
    assert [call.args[3] for call in env.client.report.await_args_list] == [False]


def test_a_proposal_names_the_keys_and_never_a_value(env):
    env.client.post_to_queue.return_value = SimpleNamespace(
        status_code=201, json=lambda: {"approval_id": str(APPROVAL), "status": "pending", "created": True}
    )

    proposal = asyncio.run(env.migration.propose_migration([*reversed(KEYS), KEYS[0]]))

    assert proposal["created"] is True
    sent = env.client.post_to_queue.await_args.args[1]
    assert sent == {"action": "slm_secret_vault_migrate", "node_id": batch_id(KEYS), "keys": KEYS}
    assert not any(value in repr(sent) for value in VALUES.values())


@pytest.mark.parametrize("keys", [[], ["autobot_internal_api_key"]], ids=["empty", "auth-bootstrap-key"])
def test_a_set_that_may_not_be_migrated_is_a_422_and_reaches_no_queue(env, keys):
    with pytest.raises(_Refused) as refused:
        asyncio.run(env.migration.propose_migration(keys))
    assert refused.value.status_code == 422
    env.client.post_to_queue.assert_not_awaited()
