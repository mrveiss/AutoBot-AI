# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rotate the root key, re-seal the SSO provider config under an approval, read every value back (#20744, #17038).

The approval client is faked at its three calls; the rows are real (SQLite) behind a two-column stand-in of
``sso_providers``; the sealing, the envelope and the reading function (``decrypt_sso_config``) are the real ones.
"""

import asyncio
import base64
import importlib
import importlib.util
import sys
import types
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from autobot_shared.audit_chain import key_id
from autobot_shared.field_encryption import decrypt_sso_config, encrypt_sso_config
from autobot_shared.secrets_envelope import PREVIOUS_ROOT_KEY_ENV, ROOT_KEY_ENV
from autobot_shared.slm_credential_actions import sso_reseal_subject

_SLM_ROOT = Path(__file__).resolve().parents[1]
OLD_KEY, NEW_KEY, LOST_KEY = (base64.urlsafe_b64encode(bytes([n]) * 32).decode() for n in (1, 2, 3))
APPROVAL = uuid.uuid4()
SUBJECT = sso_reseal_subject(key_id(base64.urlsafe_b64decode(NEW_KEY)))
FIRST, SECOND = uuid.UUID(int=1), uuid.UUID(int=2)
PLAIN = {
    FIRST: {"client_id": "app-1", "client_secret": "value-one", "bind_password": "value-two"},
    SECOND: {"private_key": "value-three", "issuer": "idp"},  # pragma: allowlist secret
}


class _Refused(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def _is_sqlalchemy(name: str) -> bool:
    return any(name == p or name.startswith(p + ".") for p in ("sqlalchemy", "aiosqlite"))


def _fake_modules(provider_model) -> dict:
    client = types.ModuleType("services.slm_approval_client")
    client.ApprovalRefused = _Refused
    client.post_to_queue, client.claim_at_queue, client.report = AsyncMock(), AsyncMock(), AsyncMock()
    sso = types.ModuleType("user_management.models.sso")
    sso.SSOProvider = provider_model
    return {
        "services.slm_approval_client": client,
        "user_management": types.ModuleType("user_management"),
        "user_management.models": types.ModuleType("user_management.models"),
        "user_management.models.sso": sso,
    }


def _provider_model():
    from sqlalchemy import JSON, Column, Uuid
    from sqlalchemy.orm import declarative_base

    class SSOProvider(declarative_base()):
        __tablename__ = "sso_providers"
        id = Column(Uuid(as_uuid=True), primary_key=True)
        config = Column(JSON, nullable=False)

    return SSOProvider


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The real service over real SQLAlchemy (the conftest stubs it), with both root keys set after a rotation."""
    original = {name: mod for name, mod in sys.modules.items() if _is_sqlalchemy(name)}
    for name in original:
        del sys.modules[name]
    try:
        for name in ("sqlalchemy", "sqlalchemy.ext.asyncio", "sqlalchemy.orm", "sqlalchemy.dialects.sqlite.aiosqlite"):
            importlib.import_module(name)
        model = _provider_model()
        fakes = _fake_modules(model)
        for name, module in fakes.items():
            monkeypatch.setitem(sys.modules, name, module)
        spec = importlib.util.spec_from_file_location(
            "_sso_reseal_under_test", _SLM_ROOT / "services" / "sso_config_reseal.py"
        )
        service = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, service)
        spec.loader.exec_module(service)
        monkeypatch.setenv(ROOT_KEY_ENV, NEW_KEY)
        monkeypatch.setenv(PREVIOUS_ROOT_KEY_ENV, OLD_KEY)
        url = f"sqlite+aiosqlite:///{tmp_path / 'sso_reseal.db'}"
        yield types.SimpleNamespace(
            service=service, model=model, client=fakes["services.slm_approval_client"], url=url, audit=AsyncMock()
        )
    finally:
        for name in [name for name in sys.modules if _is_sqlalchemy(name)]:
            del sys.modules[name]
        sys.modules.update(original)


def _sealed_under(monkeypatch, key: str, config: dict, provider_id: uuid.UUID) -> dict:
    with monkeypatch.context() as patched:
        patched.setenv(ROOT_KEY_ENV, key)
        return encrypt_sso_config(config, provider_id=str(provider_id))


def _in_db(env, work):
    """Run ``work(session)`` on a fresh engine over the test's database file."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    async def _run():
        engine = create_async_engine(env.url)  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(env.model.metadata.create_all)
        async with AsyncSession(engine, expire_on_commit=False) as session:
            result = await work(session)
        await engine.dispose()
        return result

    return asyncio.run(_run())


def _seed(env, configs: dict) -> None:
    async def _work(session):
        session.add_all([env.model(id=key, config=value) for key, value in configs.items()])
        await session.commit()

    _in_db(env, _work)


def _stored(env) -> dict:
    from sqlalchemy import select

    async def _work(session):
        return dict((await session.execute(select(env.model.id, env.model.config))).all())

    return _in_db(env, _work)


def _apply(env):
    return _in_db(env, lambda session: env.service.apply_sso_reseal(session, APPROVAL, env.audit))


def _seed_old(env, monkeypatch) -> None:
    _seed(env, {key: _sealed_under(monkeypatch, OLD_KEY, value, key) for key, value in PLAIN.items()})


def test_after_a_rotation_every_value_reads_again_under_the_new_key(env, monkeypatch):
    _seed_old(env, monkeypatch)
    outcome = _apply(env)
    assert (outcome.resealed, outcome.unchanged, outcome.failed) == (3, 0, [])
    monkeypatch.delenv(PREVIOUS_ROOT_KEY_ENV)
    for key, config in _stored(env).items():
        assert decrypt_sso_config(config, provider_id=str(key)) == PLAIN[key]
    env.client.claim_at_queue.assert_awaited_once_with("slm_sso_config_reseal", APPROVAL, {"node_id": SUBJECT})
    assert env.client.report.await_args.args[3] is True
    states = [call.args for call in env.audit.await_args_list]
    assert states.index((FIRST, "client_secret", "started")) < states.index((FIRST, "client_secret", "resealed"))
    assert sorted(a[2] for a in states) == ["resealed"] * 3 + ["started"] * 3


def test_a_refused_claim_changes_nothing(env, monkeypatch):
    _seed_old(env, monkeypatch)
    before = _stored(env)
    env.client.claim_at_queue.side_effect = _Refused(403, "the approval does not authorize this change")
    with pytest.raises(_Refused):
        _apply(env)
    assert _stored(env) == before
    env.client.report.assert_not_awaited()


def test_a_value_under_neither_key_is_left_and_named_and_the_others_reseal(env, monkeypatch):
    lost = _sealed_under(monkeypatch, LOST_KEY, {"client_secret": "value-lost"}, FIRST)
    _seed(env, {FIRST: lost, SECOND: _sealed_under(monkeypatch, OLD_KEY, PLAIN[SECOND], SECOND)})
    outcome = _apply(env)
    assert outcome.failed == [f"{FIRST}:client_secret"] and outcome.resealed == 1
    assert _stored(env)[FIRST] == lost
    *_, applied, detail = env.client.report.await_args.args
    assert applied is False and "failed 1; see the SLM audit" in detail
    env.audit.assert_any_await(FIRST, "client_secret", "failed")
    recorded = str(env.audit.await_args_list)
    assert "value-" not in recorded and lost["client_secret"] not in recorded


def test_a_second_run_changes_nothing_and_plaintext_stays(env, monkeypatch):
    plaintext = uuid.UUID(int=3)
    _seed_old(env, monkeypatch)
    _seed(env, {plaintext: {"client_secret": "never-sealed"}})  # pragma: allowlist secret
    _apply(env)
    once = _stored(env)
    outcome = _apply(env)
    assert (outcome.resealed, outcome.unchanged, outcome.failed) == (0, 4, [])
    assert _stored(env) == once
    assert once[plaintext] == {"client_secret": "never-sealed"}  # pragma: allowlist secret


def test_one_broken_row_does_not_stop_the_others(env, monkeypatch):
    _seed(env, {FIRST: ["not", "a", "config"], SECOND: _sealed_under(monkeypatch, OLD_KEY, PLAIN[SECOND], SECOND)})
    outcome = _apply(env)
    assert outcome.failed == [f"{FIRST} (row not re-sealed)"] and outcome.resealed == 1
    assert env.client.report.await_args.args[3] is False


def test_a_row_is_not_written_when_its_audit_entry_cannot_be(env, monkeypatch):
    _seed_old(env, monkeypatch)
    before = _stored(env)
    env.audit.side_effect = OSError("audit database down")
    outcome = _apply(env)
    assert _stored(env) == before and outcome.resealed == 0
    assert env.client.report.await_args.args[3] is False


def test_results_the_audit_cannot_record_after_the_write_are_counted(env, monkeypatch):
    _seed_old(env, monkeypatch)

    async def _only_started(provider_id, name, state):
        if state != "started":
            raise OSError("audit database down")

    env.audit.side_effect = _only_started
    outcome = _apply(env)
    assert (outcome.resealed, outcome.unrecorded, outcome.failed) == (3, 3, [])


def test_a_failed_write_is_recorded_for_each_started_field(env, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    _seed(env, {FIRST: _sealed_under(monkeypatch, OLD_KEY, PLAIN[FIRST], FIRST)})
    real = AsyncSession.execute

    async def _no_writes(session, statement, *args, **kwargs):
        if statement.is_update:
            raise OSError("database down")
        return await real(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", _no_writes)
    outcome = _apply(env)
    assert outcome.failed == [f"{FIRST} (row not re-sealed)"]
    states = [call.args for call in env.audit.await_args_list]
    expected = [(FIRST, name, state) for name in ("bind_password", "client_secret") for state in ("failed", "started")]
    assert sorted(states) == expected


def test_a_provider_saved_since_it_was_read_is_not_overwritten(env, monkeypatch):
    """SQLite compares the JSON column as text; the statement Postgres gets is checked for the comparison."""
    from sqlalchemy.dialects import postgresql

    read = _sealed_under(monkeypatch, OLD_KEY, PLAIN[FIRST], FIRST)
    saved_since = {"client_id": "app-1-edited"}
    _seed(env, {FIRST: saved_since})
    out = env.service.ResealOutcome()
    statements = []

    async def _work(session):
        real = session.sync_session.execute
        with monkeypatch.context() as patched:
            patched.setattr(
                session.sync_session, "execute", lambda stmt, *a, **kw: statements.append(stmt) or real(stmt, *a, **kw)
            )
            await env.service._reseal_row(session, FIRST, read, env.service._root_keys()[1], out, env.audit, [])

    _in_db(env, _work)
    where = str(statements[0].compile(dialect=postgresql.dialect())).split("WHERE")[1]
    assert "sso_providers.id = " in where and "sso_providers.config = " in where
    assert _stored(env)[FIRST] == saved_since
    assert out.resealed == 0 and len(out.failed) == 2


@pytest.mark.parametrize("step", ["propose", "run"])
def test_without_the_previous_key_nothing_is_proposed_or_claimed(env, monkeypatch, step):
    monkeypatch.delenv(PREVIOUS_ROOT_KEY_ENV)
    with pytest.raises(_Refused) as refused:
        if step == "propose":
            asyncio.run(env.service.propose_sso_reseal())
        else:
            _apply(env)
    assert refused.value.status_code == 409 and PREVIOUS_ROOT_KEY_ENV in refused.value.reason
    env.client.post_to_queue.assert_not_awaited()
    env.client.claim_at_queue.assert_not_awaited()


def test_a_previous_key_equal_to_the_current_one_is_refused_before_the_claim(env, monkeypatch):
    monkeypatch.setenv(PREVIOUS_ROOT_KEY_ENV, NEW_KEY)
    with pytest.raises(_Refused) as refused:
        _apply(env)
    assert refused.value.status_code == 409
    env.client.claim_at_queue.assert_not_awaited()


def test_the_proposal_is_bound_to_the_current_root_key(env):
    env.client.post_to_queue.return_value = types.SimpleNamespace(status_code=201, json=lambda: {"created": True})
    asyncio.run(env.service.propose_sso_reseal())
    assert env.client.post_to_queue.await_args.args[1] == {"action": "slm_sso_config_reseal", "node_id": SUBJECT}
