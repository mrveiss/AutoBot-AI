# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A legacy system secret moves into the SLM vault only after a human's approval was claimed (#22630, #17038).

The backend's approval queue is a fake ``_post``; the vault is the real ``services/slm_vault.py`` and
envelope over in-memory rows (``tests/test_slm_vault_double.py``). The proofs: a refused claim copies and audits
nothing, an approved claim copies the value by key name and audits one ``migrate`` entry without the value,
the legacy row is kept, and the outcome is reported to the queue.
"""

import asyncio
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

_SLM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SLM_ROOT / "tests"))
import test_slm_vault_double as _slm_double  # noqa: E402

_TYPE_SYSTEM = "system-secret"

KEY, VALUE, APPROVAL = "hf_token", "legacy-value-0123", uuid.uuid4()  # pragma: allowlist secret


def _load(monkeypatch, name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, _SLM_ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def env(monkeypatch):
    double = _slm_double.install(monkeypatch)
    resolver = _load(monkeypatch, "services.system_secrets_vault", "services/system_secrets_vault.py")
    monkeypatch.setattr(resolver, "_legacy_get", AsyncMock(return_value=VALUE))
    migration = _load(monkeypatch, "_slm_secret_migration_under_test", "services/slm_secret_migration.py")
    queue = AsyncMock()
    monkeypatch.setattr(migration, "_post", queue)
    return SimpleNamespace(vault=double, migration=migration, queue=queue)


def _answer(env, status: int, body: dict | None = None) -> None:
    env.queue.return_value = SimpleNamespace(status_code=status, json=lambda: body or {})


def _apply(env):
    session = SimpleNamespace(flush=AsyncMock(), rollback=AsyncMock())
    return asyncio.run(env.migration.apply_migration(session, KEY, APPROVAL, "admin-1"))


def test_a_refused_claim_copies_and_audits_nothing(env):
    _answer(env, 403)
    with pytest.raises(env.migration.MigrationRefused) as refused:
        _apply(env)
    assert refused.value.status_code == 403
    assert env.vault.names() == [] and env.vault.audit == []


def test_an_approved_claim_copies_the_key_into_the_slm_vault_and_audits_it_without_the_value(env):
    _answer(env, 200)

    assert _apply(env) is True

    assert env.vault.names() == [KEY]
    assert asyncio.run(env.vault.module.get_secret(None, KEY)) == VALUE
    assert [(e["resource"], e["actor"], e["operation"]) for e in env.vault.audit] == [(KEY, "admin-1", "migrate")]
    assert VALUE not in repr(env.vault.audit)


def test_the_claim_is_made_before_the_copy_and_the_outcome_is_reported_after(env):
    _answer(env, 200)
    _apply(env)

    paths = [call.args[0] for call in env.queue.await_args_list]
    assert paths[0].endswith(f"/credential-approvals/{APPROVAL}/claim")
    assert paths[1].endswith(f"/credential-approvals/{APPROVAL}/outcome")
    assert env.queue.await_args_list[1].args[1]["result"] == "applied"


def test_a_key_already_in_the_vault_is_refused_before_any_claim_is_spent(env):
    asyncio.run(
        env.vault.module.set_secret(None, KEY, "already", secret_type=_TYPE_SYSTEM, actor="a")
    )  # pragma: allowlist secret
    with pytest.raises(env.migration.MigrationRefused) as refused:
        _apply(env)
    assert refused.value.status_code == 409
    env.queue.assert_not_awaited()


def test_a_proposal_names_the_key_and_never_a_value(env):
    _answer(env, 201, {"approval_id": str(APPROVAL), "status": "pending", "created": True})

    proposal = asyncio.run(env.migration.propose_migration(KEY))

    assert proposal["created"] is True
    sent = env.queue.await_args.args[1]
    assert sent == {"action": "slm_secret_vault_migrate", "node_id": KEY}
    assert VALUE not in repr(sent)


def test_a_key_the_queue_cannot_name_is_a_422(env):
    _answer(env, 422)
    with pytest.raises(env.migration.MigrationRefused) as refused:
        asyncio.run(env.migration.propose_migration("a key with spaces"))
    assert refused.value.status_code == 422
