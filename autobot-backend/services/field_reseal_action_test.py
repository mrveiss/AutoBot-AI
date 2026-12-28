# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Approving the re-seal proposal re-seals every registered value under the new root key (#20744).

A test rotates the root key and then reads every value back; it also pins that the handler is idempotent, never
touches a value it cannot read, and leaves names and counts, never a value, in the outcome.
"""

import json
import types
import uuid

import pytest

from autobot_shared.field_encryption import open_tagged, seal_tagged, storage_context
from autobot_shared.secrets_envelope import PREVIOUS_ROOT_KEY_ENV, ROOT_KEY_ENV
from llc.sync.outbound_sync import open_pm_config, seal_pm_config
from models.approval import ApprovalComment
from services import approval_execution
from services import field_reseal_action as action
from services.field_reseal_sites import redis_sites
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult
from testkit.root_key import fresh_root_key

_VALUE = "sentinel-credential-value"  # pragma: allowlist secret
_CREDS = {"api_token": _VALUE}  # pragma: allowlist secret


class _Redis:
    """The two calls the handler makes: ``get`` and the compare-and-set ``eval``."""

    def __init__(self, data):
        self.data = dict(data)

    async def get(self, key):
        return self.data.get(key)

    async def eval(self, _script, _numkeys, key, expected, new):
        if self.data.get(key) != expected:
            return 0
        self.data[key] = new
        return 1


def _seal_everything(org_ids):
    """Every registered value, sealed under the root key currently in the environment."""
    redis = {s.location: seal_tagged(_VALUE, context=storage_context("redis", s.location)) for s in redis_sites()}
    orgs = {oid: seal_pm_config(oid, _CREDS) for oid in org_ids}
    return redis, orgs


@pytest.fixture
def rotation(monkeypatch):
    """Seal under the old root key, then rotate: the new key is current, the old one is the previous key."""
    old, new = fresh_root_key(), fresh_root_key()
    monkeypatch.setenv(ROOT_KEY_ENV, old)
    org_ids = [uuid.uuid4(), uuid.uuid4()]
    redis_data, orgs = _seal_everything(org_ids)
    monkeypatch.setenv(ROOT_KEY_ENV, new)
    monkeypatch.setenv(PREVIOUS_ROOT_KEY_ENV, old)
    redis = _Redis(redis_data)

    async def _client(database="main"):
        return redis

    monkeypatch.setattr(action, "get_async_redis_client", _client)
    audited = []

    async def _audit_log(operation, **kwargs):
        audited.append((operation, kwargs))
        return True

    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _audit_log)
    return types.SimpleNamespace(redis=redis, orgs=orgs, audited=audited, org_ids=org_ids, current=new)


def _session(orgs):
    rows = [types.SimpleNamespace(id=oid, external_pm_config=blob) for oid, blob in orgs.items()]
    return FakeAsyncSession(results=[FakeResult(rows)] + [FakeResult(rowcount=1) for _ in rows])


def _approval():
    return types.SimpleNamespace(id=uuid.uuid4(), decided_by_user="alice")


def _written_blobs(session):
    return [s.compile().params["external_pm_config"] for s in session.statements if s.is_update]


def _outcome(session):
    return next(o.body for o in session.added if isinstance(o, ApprovalComment))


@pytest.mark.asyncio
async def test_rotate_then_approve_makes_every_value_readable_under_the_new_key(rotation):
    for site in redis_sites():
        with pytest.raises(Exception):
            open_tagged(rotation.redis.data[site.location], context=storage_context("redis", site.location))
    session = _session(rotation.orgs)

    await action.execute_field_reseal(_approval(), session)

    for site in redis_sites():
        stored = rotation.redis.data[site.location]
        assert open_tagged(stored, context=storage_context("redis", site.location)) == _VALUE
    blobs = _written_blobs(session)
    assert len(blobs) == 2
    for oid, blob in zip(rotation.org_ids, blobs):
        assert open_pm_config(blob, oid) == _CREDS
    assert "did NOT run" not in _outcome(session)


@pytest.mark.asyncio
async def test_a_second_run_changes_nothing(rotation):
    first_run = _session(rotation.orgs)
    await action.execute_field_reseal(_approval(), first_run)
    resealed = dict(zip(rotation.org_ids, _written_blobs(first_run)))
    after_first = dict(rotation.redis.data)

    second_run = _session(resealed)
    await action.execute_field_reseal(_approval(), second_run)

    assert rotation.redis.data == after_first, "an already re-sealed value must be skipped, not sealed again"
    assert _written_blobs(second_run) == []
    assert "0 re-sealed" in _outcome(second_run)


@pytest.mark.asyncio
async def test_an_unreadable_value_is_left_as_it_was_and_named(rotation, monkeypatch):
    victim = redis_sites()[0]
    monkeypatch.setenv(ROOT_KEY_ENV, fresh_root_key())  # a third key neither side knows
    foreign = seal_tagged(_VALUE, context=storage_context("redis", victim.location))
    monkeypatch.setenv(ROOT_KEY_ENV, rotation.current)
    rotation.redis.data[victim.location] = foreign
    session = _session({})

    await action.execute_field_reseal(_approval(), session)

    assert rotation.redis.data[victim.location] == foreign
    body = _outcome(session)
    assert "did NOT run" in body and victim.name in body and _VALUE not in body


@pytest.mark.asyncio
async def test_a_value_saved_while_re_sealing_is_not_overwritten(rotation):
    site = redis_sites()[0]

    async def _racing_eval(_script, _numkeys, key, expected, new):
        rotation.redis.data[key] = "saved-by-the-product"
        return 0

    rotation.redis.eval = _racing_eval
    session = _session({})

    await action.execute_field_reseal(_approval(), session)

    assert rotation.redis.data[site.location] == "saved-by-the-product"
    assert "changed while re-sealing" in _outcome(session)


@pytest.mark.asyncio
async def test_without_the_previous_root_key_nothing_is_changed(rotation, monkeypatch):
    monkeypatch.delenv(PREVIOUS_ROOT_KEY_ENV)
    before = dict(rotation.redis.data)
    session = _session(rotation.orgs)

    await action.execute_field_reseal(_approval(), session)

    assert rotation.redis.data == before and _written_blobs(session) == []
    assert "did NOT run" in _outcome(session)


@pytest.mark.asyncio
async def test_the_audit_row_names_the_actor_and_sites_but_no_value(rotation):
    await action.execute_field_reseal(_approval(), _session(rotation.orgs))

    operation, kwargs = rotation.audited[-1]
    assert operation == "field_seal.reseal" and kwargs["user_id"] == "alice"
    assert _VALUE not in json.dumps(kwargs, default=str)
    assert "telegram_bot_token" in kwargs["details"]["reason"]


def test_the_action_is_server_only_and_admin_decided():
    action.register_field_reseal()
    assert approval_execution.is_server_only_action(action.ACTION)
    assert approval_execution.action_needs_elevated_approver(action.ACTION)


@pytest.mark.asyncio
async def test_one_malformed_value_is_one_named_failure_and_the_rest_are_resealed(rotation):
    victim, healthy = redis_sites()[0], redis_sites()[1]
    rotation.redis.data[victim.location] = "enc:fe1.!!!not-base64!!!"
    session = _session(rotation.orgs)

    await action.execute_field_reseal(_approval(), session)

    assert rotation.redis.data[victim.location] == "enc:fe1.!!!not-base64!!!"
    assert (
        open_tagged(rotation.redis.data[healthy.location], context=storage_context("redis", healthy.location)) == _VALUE
    )
    assert victim.name in _outcome(session) and len(_written_blobs(session)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_call", ["get", "eval"])
async def test_a_redis_error_on_one_site_is_that_sites_failure_and_the_rest_are_resealed(rotation, failing_call):
    victim, healthy = redis_sites()[0], redis_sites()[1]
    before = rotation.redis.data[victim.location]
    real = getattr(rotation.redis, failing_call)

    async def flaky(*args):
        if victim.location in args:
            raise ConnectionError("redis went away")
        return await real(*args)

    setattr(rotation.redis, failing_call, flaky)
    session = _session(rotation.orgs)

    await action.execute_field_reseal(_approval(), session)

    assert rotation.redis.data[victim.location] == before  # untouched
    assert (
        open_tagged(rotation.redis.data[healthy.location], context=storage_context("redis", healthy.location)) == _VALUE
    )
    body = _outcome(session)
    assert "did NOT run" in body and victim.name in body and "1 re-sealed" in body  # the healthy site counted
    assert len(_written_blobs(session)) == 2  # the PM configs re-sealed before it were not lost


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["select", "update"])
async def test_a_database_error_on_the_pm_site_is_its_failure_and_the_redis_sites_reseal(rotation, failing):
    """#22994: the PM-config site raises, yet every Redis site is re-sealed and the outcome is recorded."""
    rows = [types.SimpleNamespace(id=oid, external_pm_config=blob) for oid, blob in rotation.orgs.items()]
    boom = ConnectionError("database went away")
    results = [boom] if failing == "select" else [FakeResult(rows), FakeResult(rowcount=1), boom]
    session = FakeAsyncSession(results=results)

    await action.execute_field_reseal(_approval(), session)

    for site in redis_sites():
        assert (
            open_tagged(rotation.redis.data[site.location], context=storage_context("redis", site.location)) == _VALUE
        )
    body = _outcome(session)
    assert "did NOT run" in body
    assert f"{action.PM_SITE}: 0 re-sealed, 0 unchanged, FAILED {action.PM_SITE} (database error)" in body
    assert session.rollbacks == 1  # the savepoint undid the PM site's partial writes, nothing else


@pytest.mark.asyncio
async def test_a_lost_connection_on_the_pm_site_resets_the_transaction_before_the_outcome_is_recorded(rotation):
    """A savepoint rollback cannot repair an invalidated connection: the outer transaction is rolled back and the
    approval reloaded, so the outcome commit does not hit ``PendingRollbackError``."""
    from sqlalchemy.exc import DBAPIError

    lost = DBAPIError("SELECT 1", {}, ConnectionError("gone"), connection_invalidated=True)
    session = FakeAsyncSession(results=[lost])
    approval = session._loaded(_approval())  # a refresh needs an instance the session has loaded

    await action.execute_field_reseal(approval, session)

    assert session.rollbacks == 2  # the savepoint, then the outer transaction
    assert session.refreshed == [approval]
    assert "did NOT run" in _outcome(session)


@pytest.mark.asyncio
async def test_a_failed_transaction_reset_is_named_and_the_redis_sites_still_reseal(rotation):
    """The database is still down when the reset reloads the approval: no swallowing, and Redis is not skipped."""
    from sqlalchemy.exc import DBAPIError

    attempts = []

    def _down(_instance):  # the first reload fails; by the time the outcome is recorded the database is back
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("still down")

    lost = DBAPIError("SELECT 1", {}, ConnectionError("gone"), connection_invalidated=True)
    session = FakeAsyncSession(results=[lost], on_refresh=_down)
    approval = session._loaded(_approval())

    await action.execute_field_reseal(approval, session)

    for site in redis_sites():
        assert (
            open_tagged(rotation.redis.data[site.location], context=storage_context("redis", site.location)) == _VALUE
        )
    body = _outcome(session)
    assert "did NOT run" in body and f"{action.PM_SITE} (transaction reset failed)" in body
    assert session.rollbacks == 3  # savepoint, outer reset, and the failed reload's own transaction
    assert session.refreshed == [approval, approval]  # the reload is retried once the outcome is recorded


@pytest.mark.asyncio
async def test_a_failed_outcome_record_still_reloads_the_approval_and_raises_its_own_error(rotation, monkeypatch):
    """Reset and record both fail: the record's error reaches the dispatcher, after one more reload attempt."""
    from sqlalchemy.exc import DBAPIError

    attempts = []

    def _down(_instance):  # the reset's reload fails; the retry after the failed record succeeds
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("still down")

    async def _record_fails(*_args, **_kwargs):
        raise ConnectionError("record could not commit")

    monkeypatch.setattr(action, "_record", _record_fails)
    lost = DBAPIError("SELECT 1", {}, ConnectionError("gone"), connection_invalidated=True)
    session = FakeAsyncSession(results=[lost], on_refresh=_down)
    approval = session._loaded(_approval())

    with pytest.raises(ConnectionError, match="record could not commit"):
        await action.execute_field_reseal(approval, session)
    assert session.rollbacks == 4  # savepoint, outer reset, failed reload's transaction, the failed record's
    assert session.refreshed == [approval, approval]  # the dispatcher's error path can read the approval


@pytest.mark.asyncio
async def test_the_outcome_is_recorded_even_when_the_approval_stays_expired_after_a_failed_reload(rotation):
    """After the outer rollback the ORM approval is expired; when the reload fails, reading it would raise
    (``MissingGreenlet`` on a real session), so the record must come from values captured before the reset."""
    from sqlalchemy.exc import DBAPIError

    approval_id = uuid.uuid4()

    class _ExpiringApproval:
        def __init__(self, session):
            self._session = session

        def _live(self, value):
            if self._session.rollbacks >= 2:  # the savepoint, then the outer rollback: expired
                raise RuntimeError("attribute access on an expired instance")
            return value

        id = property(lambda self: self._live(approval_id))
        decided_by_user = property(lambda self: self._live("alice"))

    attempts = []

    def _down(_instance):  # the first reload fails; by the time the outcome is recorded the database is back
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("still down")

    lost = DBAPIError("SELECT 1", {}, ConnectionError("gone"), connection_invalidated=True)
    session = FakeAsyncSession(results=[lost], on_refresh=_down)

    approval = session._loaded(_ExpiringApproval(session))
    await action.execute_field_reseal(approval, session)

    comment = next(o for o in session.added if isinstance(o, ApprovalComment))
    assert comment.approval_id == approval_id and "transaction reset failed" in comment.body
