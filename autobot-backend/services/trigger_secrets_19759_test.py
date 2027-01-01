# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Webhook trigger secrets fail closed and legacy plaintext is reported, not rewritten (#19759)."""

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api.triggers import create_trigger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import TTL_1_HOUR
from services import trigger_secrets
from services.trigger_secrets import (
    EncryptionUnavailableError,
    SecretStorageError,
    find_plaintext_secret_trigger_ids,
)
from services.trigger_service import TriggerConfig, TriggerService, TriggerType
from services.trigger_service_test import _fake_async_redis_store, _fake_redis_store

LEGACY = "ab" * 32
_PREFIX = trigger_secrets.SECRET_PREFIX


def _session_with_pending(approvals: list) -> MagicMock:
    """An async session whose pending-approval query returns *approvals*."""
    session = MagicMock()
    session.execute = AsyncMock(
        return_value=MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=approvals))))
    )
    return session


def _pending(ids: list[str], kind: str = trigger_secrets.PROPOSAL_KIND) -> MagicMock:
    return MagicMock(context={"kind": kind, "trigger_ids": ids}, status="pending", decided_at=None)


def _rejected(ids: list[str], days_ago: float) -> MagicMock:
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return MagicMock(
        context={"kind": trigger_secrets.PROPOSAL_KIND, "trigger_ids": ids}, status="rejected", decided_at=when
    )


def _redis_with_plaintext(*ids: str) -> MagicMock:
    redis = _fake_redis_store()
    redis.scan_iter = lambda match: iter([f"{_PREFIX}{i}" for i in ids])
    redis.get.side_effect = {f"{_PREFIX}{i}": LEGACY for i in ids}.get
    return redis


@pytest.fixture()
def no_encryption(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trigger_secrets, "_encryption_service", None)
    monkeypatch.setattr("encryption_service.EncryptionService", MagicMock(side_effect=ValueError("no key")))


@pytest.fixture()
def with_encryption(monkeypatch: pytest.MonkeyPatch) -> None:
    from encryption_service import EncryptionService

    monkeypatch.setattr(trigger_secrets, "_encryption_service", EncryptionService(master_key="k" * 48))


def _webhook() -> TriggerConfig:
    return TriggerConfig(trigger_type=TriggerType.WEBHOOK, workflow_id="wf-1", config={})


@pytest.mark.asyncio
async def test_register_webhook_without_encryption_raises_and_stores_nothing(no_encryption) -> None:
    redis = _fake_async_redis_store()
    svc = TriggerService()
    with patch("services.trigger_service.get_async_redis_client", return_value=redis):
        with pytest.raises(EncryptionUnavailableError):
            await svc.register_trigger(_webhook())
    redis.setex.assert_not_called()
    redis.sadd.assert_not_called()
    assert svc._webhook_secrets == {}


@pytest.mark.asyncio
async def test_non_webhook_trigger_needs_no_encryption(no_encryption) -> None:
    cfg = TriggerConfig(trigger_type=TriggerType.CRON, workflow_id="wf", config={"cron_expression": "* * * * *"})
    with patch("services.trigger_service.get_async_redis_client", return_value=_fake_async_redis_store()):
        assert await TriggerService().register_trigger(cfg)


@pytest.mark.asyncio
async def test_stored_secret_is_ciphertext(with_encryption) -> None:
    redis = _fake_async_redis_store()
    with patch("services.trigger_service.get_async_redis_client", return_value=redis):
        svc = TriggerService()
        tid = await svc.register_trigger(_webhook())
    stored = await redis.get(f"{_PREFIX}{tid}")
    assert stored != svc._webhook_secrets[tid]
    assert not trigger_secrets.is_legacy_plaintext(stored)


@pytest.mark.asyncio
@pytest.mark.parametrize("fixture", ["with_encryption", "no_encryption"])
async def test_legacy_plaintext_secret_still_verifies(fixture, request) -> None:
    request.getfixturevalue(fixture)
    redis = _fake_async_redis_store()
    await redis.setex(f"{_PREFIX}t1", TTL_1_HOUR, LEGACY)
    body = b"{}"
    sig = "sha256=" + hmac.new(LEGACY.encode(), body, hashlib.sha256).hexdigest()
    with patch("services.trigger_service.get_async_redis_client", return_value=redis):
        assert await TriggerService().validate_webhook_signature("t1", body, sig)


@pytest.mark.asyncio
async def test_create_trigger_api_maps_unavailable_encryption_to_503() -> None:
    service = MagicMock()
    service.register_trigger = AsyncMock(side_effect=EncryptionUnavailableError("internal detail: key missing"))
    request = MagicMock(trigger_type=TriggerType.WEBHOOK, workflow_id="wf", config={}, conditions=[], enabled=True)
    with patch("api.triggers.get_trigger_service", return_value=service):
        with pytest.raises(HTTPException) as exc:
            await create_trigger(request, current_user={"username": "u"})
    assert exc.value.status_code == 503
    assert "internal detail" not in exc.value.detail


def test_detector_lists_only_plaintext_ids_and_never_values(with_encryption, caplog) -> None:
    redis = _fake_redis_store()
    redis.scan_iter = lambda match: iter([f"{_PREFIX}b".encode(), f"{_PREFIX}a", f"{_PREFIX}c"])
    ciphertext = trigger_secrets.encrypt_secret(LEGACY)
    values = {f"{_PREFIX}a": LEGACY, f"{_PREFIX}b": "cd" * 32, f"{_PREFIX}c": ciphertext}
    redis.get.side_effect = values.get
    assert find_plaintext_secret_trigger_ids(redis) == ["a", "b"]
    assert LEGACY not in caplog.text and "cd" * 32 not in caplog.text
    redis.setex.assert_not_called()
    redis.delete.assert_not_called()


@pytest.mark.asyncio
async def test_proposal_carries_ids_only_and_rewrites_nothing() -> None:
    redis = _fake_redis_store()
    redis.scan_iter = lambda match: iter([f"{_PREFIX}t1"])
    redis.get.side_effect = {f"{_PREFIX}t1": LEGACY}.get
    request_approval = AsyncMock(return_value="approval")
    with patch("llc.services.approval.ApprovalService.request_approval", request_approval):
        result = await trigger_secrets.propose_plaintext_secret_rewrite(_session_with_pending([]), redis)
    assert result == "approval"
    payload = request_approval.call_args.kwargs["payload"]
    assert payload["trigger_ids"] == ["t1"]
    assert LEGACY not in repr(payload)
    redis.setex.assert_not_called()
    redis.delete.assert_not_called()


@pytest.mark.asyncio
async def test_no_plaintext_means_no_proposal() -> None:
    redis = _fake_redis_store()
    redis.scan_iter = lambda match: iter([])
    assert await trigger_secrets.propose_plaintext_secret_rewrite(_session_with_pending([]), redis) is None


@pytest.mark.asyncio
async def test_pending_proposal_for_the_same_set_is_not_filed_again() -> None:
    request_approval = AsyncMock(return_value="approval")
    session = _session_with_pending([_pending(["t2", "t1"])])
    with patch("llc.services.approval.ApprovalService.request_approval", request_approval):
        result = await trigger_secrets.propose_plaintext_secret_rewrite(session, _redis_with_plaintext("t1", "t2"))
    assert result is None
    request_approval.assert_not_called()


@pytest.mark.asyncio
async def test_a_changed_set_or_other_kind_is_proposed() -> None:
    request_approval = AsyncMock(return_value="approval")
    pending = [_pending(["t1"]), _pending(["t1", "t2"], kind="something_else")]
    with patch("llc.services.approval.ApprovalService.request_approval", request_approval):
        result = await trigger_secrets.propose_plaintext_secret_rewrite(
            _session_with_pending(pending), _redis_with_plaintext("t1", "t2")
        )
    assert result == "approval"


@pytest.mark.asyncio
async def test_audit_task_proposes_commits_then_publishes() -> None:
    from llc.scheduler import trigger_secret_audit as audit

    order: list[str] = []
    session = MagicMock()
    session.commit = AsyncMock(side_effect=lambda: order.append("commit"))
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    publish = AsyncMock(side_effect=lambda a: order.append("publish"))
    with (
        patch.object(audit, "get_redis_client", return_value=MagicMock()),
        patch.object(audit, "get_async_session_factory", return_value=factory),
        patch.object(audit, "propose_plaintext_secret_rewrite", AsyncMock(return_value="approval")),
        patch("llc.services.approval.ApprovalService.publish_requested", publish),
    ):
        assert await audit._async_audit() == {"proposed": True}
    assert order == ["commit", "publish"]


def test_audit_entry_point_runs_the_async_audit() -> None:
    from llc.scheduler import trigger_secret_audit as audit

    with patch.object(audit, "_async_audit", AsyncMock(return_value={"proposed": False})):
        assert audit.run_trigger_secret_audit.run() == {"proposed": False}


def test_audit_is_scheduled_from_a_registered_env_backed_setting() -> None:
    from autobot_shared import env_registry, env_registry_llc  # noqa: F401
    from testkit.beat_schedule import beat_schedule_entries

    assert "AUTOBOT_TRIGGER_SECRET_AUDIT_SCHEDULE" in env_registry.REGISTRY
    entry = beat_schedule_entries()["llc-trigger-secret-audit"]
    assert entry["task"] == "llc.scheduler.trigger_secret_audit.run_trigger_secret_audit"
    assert entry["schedule"] == "crontab_from_string(TRIGGER_SECRET_AUDIT_SCHEDULE)"


@pytest.mark.asyncio
async def test_secret_write_failure_fails_registration_and_stores_nothing(with_encryption) -> None:
    redis = _fake_async_redis_store()
    redis.setex.side_effect = ConnectionError("redis down: host=10.0.0.1")
    svc = TriggerService()
    with patch("services.trigger_service.get_async_redis_client", return_value=redis):
        with pytest.raises(SecretStorageError):
            await svc.register_trigger(_webhook())
    redis.sadd.assert_not_called()
    assert svc._webhook_secrets == {}


def _fail_nth_persist_write(redis: MagicMock, n: int) -> None:
    """Make the nth of the three trigger writes (setex, sadd index, sadd by-workflow) raise."""
    calls = {"n": 0}
    setex, sadd = redis.setex.side_effect, redis.sadd.side_effect

    def bump():
        calls["n"] += 1
        if calls["n"] == n:
            raise ConnectionError("down")

    def fake_setex(key, ttl, value):
        if key.startswith(_PREFIX):
            return setex(key, ttl, value)
        bump()
        return setex(key, ttl, value)

    def fake_sadd(key, *vals):
        bump()
        return sadd(key, *vals)

    redis.setex.side_effect, redis.sadd.side_effect = fake_setex, fake_sadd


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_write", [1, 2, 3])
async def test_a_failed_trigger_write_leaves_neither_trigger_nor_secret(with_encryption, failing_write) -> None:
    redis = _fake_async_redis_store()
    svc = TriggerService()
    with patch("services.trigger_service.get_async_redis_client", return_value=redis):
        keeper = await svc.register_trigger(_webhook())
        _fail_nth_persist_write(redis, failing_write)
        with pytest.raises(ConnectionError):
            await svc.register_trigger(_webhook())
        remaining = {t.id for t in await svc.list_triggers()}
        by_workflow = {decode_redis_value(i) for i in await redis.smembers("workflows:triggers:by_workflow:wf-1")}
    assert remaining == {keeper} == by_workflow
    assert await redis.get(f"{_PREFIX}{keeper}") is not None
    stored_secrets = [c.args[0] for c in redis.setex.call_args_list if c.args[0].startswith(_PREFIX)]
    assert len(stored_secrets) == 2 and await redis.get(stored_secrets[1]) is None


@pytest.mark.asyncio
async def test_create_trigger_api_maps_a_secret_write_failure_to_503() -> None:
    service = MagicMock()
    service.register_trigger = AsyncMock(side_effect=SecretStorageError("Webhook secret could not be stored"))
    request = MagicMock(trigger_type=TriggerType.WEBHOOK, workflow_id="wf", config={}, conditions=[], enabled=True)
    with patch("api.triggers.get_trigger_service", return_value=service):
        with pytest.raises(HTTPException) as exc:
            await create_trigger(request, current_user={"username": "u"})
    assert exc.value.status_code == 503
    assert "not created" in exc.value.detail


@pytest.mark.asyncio
async def test_encrypt_value_error_is_a_503_without_inner_text(monkeypatch) -> None:
    enc = MagicMock()
    enc.encrypt.side_effect = ValueError("Encryption failed: key=SUPERSECRET")
    monkeypatch.setattr(trigger_secrets, "_encryption_service", enc)
    request = MagicMock(trigger_type=TriggerType.WEBHOOK, workflow_id="wf", config={}, conditions=[], enabled=True)
    redis = _fake_async_redis_store()
    with (
        patch("services.trigger_service.get_async_redis_client", return_value=redis),
        patch("api.triggers.get_trigger_service", return_value=TriggerService()),
    ):
        with pytest.raises(HTTPException) as exc:
            await create_trigger(request, current_user={"username": "u"})
    assert exc.value.status_code == 503
    assert "SUPERSECRET" not in exc.value.detail
    redis.setex.assert_not_called()


async def _proposed(existing: list, *ids: str) -> object:
    request_approval = AsyncMock(return_value="approval")
    with patch("llc.services.approval.ApprovalService.request_approval", request_approval):
        return await trigger_secrets.propose_plaintext_secret_rewrite(
            _session_with_pending(existing), _redis_with_plaintext(*ids)
        )


@pytest.mark.asyncio
async def test_a_recent_rejection_suppresses_refiling_the_same_set() -> None:
    assert await _proposed([_rejected(["t1", "t2"], days_ago=1)], "t1", "t2") is None


@pytest.mark.asyncio
async def test_a_rejection_older_than_the_window_allows_a_new_proposal() -> None:
    assert (
        await _proposed([_rejected(["t1"], days_ago=trigger_secrets.REJECTION_SUPPRESS_DAYS + 5)], "t1") == "approval"
    )


@pytest.mark.asyncio
async def test_a_pending_superset_covers_a_smaller_changed_set() -> None:
    assert await _proposed([_pending(["t1", "t2", "t3"])], "t1", "t2") is None


@pytest.mark.asyncio
async def test_a_grown_set_is_proposed_anew() -> None:
    assert await _proposed([_pending(["t1"]), _rejected(["t2"], days_ago=1)], "t1", "t2") == "approval"


@pytest.mark.asyncio
async def test_publish_failure_is_logged_with_the_proposal_id(caplog) -> None:
    from llc.scheduler import trigger_secret_audit as audit

    approval = MagicMock(id="prop-42")
    with patch("llc.services.approval.ApprovalService.publish_requested", AsyncMock(side_effect=RuntimeError("x"))):
        await audit._publish(approval)
    assert "prop-42" in caplog.text
