# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the operator entry points of the ONE approved bulk migration (#22630, #17038, #10088 Task 6a).

Real-load pattern (same technique as ``services/system_secrets_vault_test.py``): the real sqlalchemy and
product modules over an in-memory SQLite DB seeded with legacy rows; the SLM vault is the real
``services/slm_vault.py`` and envelope over in-memory rows, and the backend's approval queue is a fake.

Proofs: the proposal carries key NAMES only (an SSO key included, the auth-bootstrap key never); a run after
approval copies N keys including an SSO key, with one audit entry per key; the legacy rows are kept; an
idempotent rerun copies nothing; the SSO entry point is the same path limited to SSO keys.
"""

import asyncio
import importlib
import importlib.util
import os
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.slm_credential_actions import batch_id

_SLM_ROOT = Path(__file__).parent.parent
for _p in (str(_SLM_ROOT), str(_SLM_ROOT.parent), str(_SLM_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import test_slm_vault_double as _slm_double  # noqa: E402

os.environ.setdefault("SLM_ENCRYPTION_KEY", "unit-test-encryption-key-0123456789abcdef")
os.environ.setdefault("AUTOBOT_INTERNAL_API_KEY", "unit-test-internal-api-key")

_SWAP_KEYS = (
    "models.database",
    "services.encryption",
    "services.system_secrets_vault",
    "services.slm_secret_migration",
    "services.slm_approval_client",
    "user_management.services.sso_secrets",
    "migrations.migrate_system_secrets_to_vault",
    "migrations.migrate_sso_to_unified_vault",
)

APPROVAL = uuid.uuid4()
_TYPE = "system-secret"  # pragma: allowlist secret -- the type label of a system entry
SSO_KEY = f"sso:provider:{uuid.uuid4()}:client_secret"
SEEDED = {
    "hf_token": "real-hf-token",  # pragma: allowlist secret
    "autobot_internal_api_key": "irreducible-value",  # pragma: allowlist secret
    "scim_bearer_token": "scim-token-value",  # pragma: allowlist secret
    SSO_KEY: "sso-client-secret-value",  # pragma: allowlist secret
}
ELIGIBLE = sorted(k for k in SEEDED if k != "autobot_internal_api_key")


def _is_swap_key(name: str) -> bool:
    return name in _SWAP_KEYS or any(name == p or name.startswith(p + ".") for p in ("sqlalchemy", "aiosqlite"))


def _load_real_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    with _slm_double.import_seams():  # the vault consumers' package-attribute imports resolve
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class _Refused(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def _fake_approval_client() -> types.ModuleType:
    """The backend's approval queue: a proposal is accepted, the claim and report are recorded."""
    client = types.ModuleType("services.slm_approval_client")
    client.ApprovalRefused = _Refused
    client.post_to_queue = AsyncMock(
        return_value=SimpleNamespace(
            status_code=201, json=lambda: {"approval_id": str(APPROVAL), "status": "pending", "created": True}
        )
    )
    client.claim_at_queue, client.report = AsyncMock(), AsyncMock()
    return client


async def _seed(db_url: str, md, enc) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_async_engine(db_url, echo=False)  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(md.Base.metadata.create_all)
    async with sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as session:
        for key, value in SEEDED.items():
            session.add(md.SystemSecret(key=key, encrypted_value=enc.encrypt_data(value)))
        await session.commit()
    await engine.dispose()


async def _legacy_keys(db_url: str, md) -> list[str]:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_async_engine(db_url, echo=False)  # canonical: ignore py-adhoc-db-engine
    async with sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as session:
        keys = sorted(k for (k,) in (await session.execute(select(md.SystemSecret.key))).all())
    await engine.dispose()
    return keys


def _load_product_modules():
    """The real resolver, migration service and the two operator entry points, over the stubs in sys.modules."""
    _load_real_module("services.system_secrets_vault", _SLM_ROOT / "services" / "system_secrets_vault.py")
    _load_real_module("services.slm_secret_migration", _SLM_ROOT / "services" / "slm_secret_migration.py")
    mig = _load_real_module(
        "migrations.migrate_system_secrets_to_vault", _SLM_ROOT / "migrations" / "migrate_system_secrets_to_vault.py"
    )
    sso = _load_real_module(
        "migrations.migrate_sso_to_unified_vault", _SLM_ROOT / "migrations" / "migrate_sso_to_unified_vault.py"
    )
    return mig, sso


@pytest.fixture
def migration_env(monkeypatch, tmp_path):
    """Real-loaded modules + an in-memory SQLite DB seeded with legacy rows, the SLM vault double, a fake queue."""
    orig_modules = {name: mod for name, mod in sys.modules.items() if _is_swap_key(name)}
    for name in list(orig_modules):
        del sys.modules[name]
    try:
        for name in ("sqlalchemy", "sqlalchemy.ext.asyncio", "sqlalchemy.orm", "sqlalchemy.dialects.sqlite.aiosqlite"):
            importlib.import_module(name)

        md = _load_real_module("models.database", _SLM_ROOT / "models" / "database.py")
        enc = _load_real_module("services.encryption", _SLM_ROOT / "services" / "encryption.py")
        vault = _slm_double.install(monkeypatch)
        client = _fake_approval_client()
        sys.modules["services.slm_approval_client"] = client
        mig, sso = _load_product_modules()

        db_url = f"sqlite+aiosqlite:///{tmp_path / 'system_secrets_migration_test.db'}"
        asyncio.run(_seed(db_url, md, enc))
        yield SimpleNamespace(mig=mig, sso=sso, vault=vault, client=client, db_url=db_url, md=md)
    finally:
        for name in [name for name in sys.modules if _is_swap_key(name)]:
            del sys.modules[name]
        for name, mod in orig_modules.items():
            sys.modules[name] = mod


def _assert_claimed_and_reported(env, outcome: str) -> None:
    """The claim and the outcome carry the migrate action, the approval and the WHOLE approved batch's subject."""
    claim_subject = {"node_id": batch_id(ELIGIBLE), "keys": ELIGIBLE}
    env.client.claim_at_queue.assert_awaited_once_with("slm_secret_vault_migrate", APPROVAL, claim_subject)
    env.client.report.assert_awaited_once_with(
        "slm_secret_vault_migrate", APPROVAL, {"node_id": batch_id(ELIGIBLE)}, True, outcome
    )


class TestMigrateSystemSecretsToVault:
    def test_the_proposal_names_every_eligible_key_and_never_a_value(self, migration_env):
        env = migration_env
        result = env.mig.migrate(env.db_url)

        sent = env.client.post_to_queue.await_args.args[1]
        assert sent == {"action": "slm_secret_vault_migrate", "node_id": batch_id(ELIGIBLE), "keys": ELIGIBLE}
        assert "autobot_internal_api_key" not in sent["keys"] and SSO_KEY in sent["keys"]
        assert not any(value in repr(sent) for value in SEEDED.values())
        assert result["proposal"]["approval_id"] == str(APPROVAL)
        assert env.vault.names() == []  # proposing copies nothing

    def test_a_run_after_approval_copies_n_keys_including_the_sso_key_with_one_audit_entry_each(self, migration_env):
        env = migration_env
        result = env.mig.migrate(env.db_url, approval_id=APPROVAL)

        assert result["copied"] == ELIGIBLE and result["skipped"] == []
        assert env.vault.names() == ELIGIBLE
        for key in ELIGIBLE:
            assert asyncio.run(env.vault.module.get_secret(None, key)) == SEEDED[key]
        assert sorted((e["resource"], e["operation"]) for e in env.vault.audit) == [(k, "migrate") for k in ELIGIBLE]
        assert not any(value in repr(env.vault.audit) for value in SEEDED.values())
        _assert_claimed_and_reported(env, f"copied {len(ELIGIBLE)}, skipped 0")

    def test_a_partly_migrated_batch_still_claims_every_approved_key(self, migration_env):
        env = migration_env
        earlier = "earlier-value"  # pragma: allowlist secret
        asyncio.run(env.vault.module.set_secret(None, ELIGIBLE[0], earlier, secret_type=_TYPE))

        result = env.mig.migrate(env.db_url, approval_id=APPROVAL)

        assert result["copied"] == ELIGIBLE[1:] and result["skipped"] == [ELIGIBLE[0]]
        _assert_claimed_and_reported(env, f"copied {len(ELIGIBLE) - 1}, skipped 0")

    def test_the_legacy_rows_are_kept(self, migration_env):
        env = migration_env
        env.mig.migrate(env.db_url, approval_id=APPROVAL)
        assert asyncio.run(_legacy_keys(env.db_url, env.md)) == sorted(SEEDED)

    def test_second_run_is_a_noop(self, migration_env):
        env = migration_env
        env.mig.migrate(env.db_url, approval_id=APPROVAL)
        audits = len(env.vault.audit)

        again = env.mig.migrate(env.db_url, approval_id=APPROVAL)

        assert again["copied"] == [] and len(env.vault.audit) == audits == len(ELIGIBLE)
        env.client.claim_at_queue.assert_awaited_once()  # nothing was left to copy, so no second approval was spent

    def test_the_sso_entry_point_is_the_same_path_limited_to_sso_keys(self, migration_env):
        env = migration_env
        env.sso.migrate(env.db_url)
        assert env.client.post_to_queue.await_args.args[1]["keys"] == [SSO_KEY]

        result = env.sso.migrate(env.db_url, approval_id=APPROVAL)
        assert result["copied"] == [SSO_KEY] and env.vault.names() == [SSO_KEY]

    def test_more_keys_than_one_approval_covers_aborts_with_a_clear_message_and_proposes_nothing(
        self, monkeypatch, migration_env
    ):
        env = migration_env
        monkeypatch.setattr(env.mig, "MIGRATION_MAX_KEYS", len(ELIGIBLE) - 1)

        with pytest.raises(RuntimeError, match="--key-prefix"):
            env.mig.migrate(env.db_url)

        env.client.post_to_queue.assert_not_awaited()

    def test_require_env_aborts_without_encryption_key(self, monkeypatch, migration_env):
        env = migration_env
        monkeypatch.delenv("SLM_ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("SLM_SECRET_KEY", raising=False)

        with pytest.raises(RuntimeError, match="SLM_ENCRYPTION_KEY or SLM_SECRET_KEY"):
            env.mig.migrate(env.db_url)

    def test_require_env_aborts_without_vault_auth(self, monkeypatch, migration_env):
        env = migration_env
        monkeypatch.delenv("AUTOBOT_INTERNAL_API_KEY", raising=False)

        with pytest.raises(RuntimeError, match="vault auth"):
            env.mig.migrate(env.db_url)
