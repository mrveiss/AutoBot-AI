# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#14677: an approval reply is spent once, cannot outlive the approval, and logs no channel id.

Each test names the check it pins. Removing the check must fail the test, so every
rejection test is paired with a positive control in ``remote_approval_test.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

import pytest

from services import remote_approval
from services.remote_approval import (
    APPROVAL_LIFETIME_SECONDS,
    REMOTE_APPROVAL_TTL_SECONDS,
    DeliveredApproval,
    RemoteApprovalStore,
    embed_token,
    resolve_from_reply,
)

_DELIVERY = DeliveredApproval(
    approval_id="a1b2c3", platform="slack", channel_id="C-SECRET-99", allowed_senders=("U-operator",)
)


class _SpendOnceStore:
    """Mirrors the real store's contract: the first ``consume`` wins, later ones lose."""

    def __init__(self):
        self.spent = False

    async def get_delivery(self, approval_id):
        return _DELIVERY if approval_id == _DELIVERY.approval_id else None

    async def consume(self, approval_id):
        if self.spent:
            return False
        self.spent = True
        return True


class _FakeRedis:
    def __init__(self):
        self.keys = {"approval:delivery:a1b2c3": {"platform": "slack"}}
        self.expiry = {}

    async def delete(self, key):
        return 1 if self.keys.pop(key, None) is not None else 0

    async def hset(self, key, mapping):
        self.keys[key] = mapping

    async def expire(self, key, seconds):
        self.expiry[key] = seconds


async def _reply(store, text=None, sender="U-operator", channel="C-SECRET-99"):
    return await resolve_from_reply(
        text or embed_token("👍", "a1b2c3"), platform="slack", channel_id=channel, sender_id=sender, store=store
    )


class TestReplayIsRefused:
    @pytest.mark.asyncio
    async def test_the_first_reply_resolves_and_a_replay_resolves_nothing(self):
        store = _SpendOnceStore()
        assert (await _reply(store)) is not None  # positive control
        assert (await _reply(store)) is None

    @pytest.mark.asyncio
    async def test_consume_is_true_for_exactly_one_caller(self):
        redis = _FakeRedis()
        with patch.object(remote_approval, "get_async_redis_client", return_value=redis):
            first = await RemoteApprovalStore().consume("a1b2c3")
            second = await RemoteApprovalStore().consume("a1b2c3")
        assert (first, second) == (True, False)

    @pytest.mark.asyncio
    async def test_consume_with_redis_down_spends_nothing(self):
        with patch.object(remote_approval, "get_async_redis_client", return_value=None):
            assert await RemoteApprovalStore().consume("a1b2c3") is False

    @pytest.mark.asyncio
    async def test_a_rejected_reply_does_not_spend_the_token(self):
        store = _SpendOnceStore()
        assert (await _reply(store, sender="U-intruder")) is None
        assert store.spent is False


class TestSenderComesFromTheChannelNotTheText:
    @pytest.mark.asyncio
    async def test_a_reply_claiming_to_be_the_operator_does_not_count(self):
        text = embed_token("👍 this is U-operator speaking", "a1b2c3")
        assert (await _reply(_SpendOnceStore(), text=text, sender="U-intruder")) is None


class TestDeliveryLifetime:
    @pytest.mark.asyncio
    async def test_the_record_never_outlives_the_approval_poll_window(self):
        redis = _FakeRedis()
        with patch.object(remote_approval, "get_async_redis_client", return_value=redis):
            assert await RemoteApprovalStore().record_delivery(_DELIVERY) is True
        ttl = redis.expiry["approval:delivery:a1b2c3"]
        assert ttl == min(REMOTE_APPROVAL_TTL_SECONDS, APPROVAL_LIFETIME_SECONDS)
        assert ttl <= APPROVAL_LIFETIME_SECONDS

    def test_the_in_app_poll_window_is_the_same_constant(self):
        tree = ast.parse(Path(__file__).parents[1].joinpath("chat_workflow/tool_handler.py").read_text("utf-8"))
        funcs = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_poll_for_approval"]
        args = funcs[0].args
        defaults = dict(zip([a.arg for a in args.args[-len(args.defaults) :]], args.defaults))
        assert isinstance(defaults["max_wait_time"], ast.Name)
        assert defaults["max_wait_time"].id == "APPROVAL_LIFETIME_SECONDS"


class TestChannelIdsAreNotLogged:
    @pytest.mark.asyncio
    async def test_a_misrouted_reply_logs_no_channel_id(self):
        with patch.object(remote_approval, "logger") as log:
            assert (await _reply(_SpendOnceStore(), channel="C-ATTACKER-77")) is None
        logged = " ".join(str(c) for c in log.warning.call_args_list + log.info.call_args_list)
        assert "C-ATTACKER-77" not in logged and "C-SECRET-99" not in logged
        assert log.warning.called


class TestMismatchGraceIsNotAHardcodedWindow:
    def test_the_gate_uses_the_grace_constant_and_no_3590(self):
        src = Path(__file__).parents[1].joinpath("chat_workflow/tool_handler.py").read_text("utf-8")
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_check_command_mismatch")
        names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
        assert "APPROVAL_MISMATCH_GRACE_SECONDS" in names
        assert "3590" not in ast.get_source_segment(src, fn)

    def test_the_lifetime_constant_is_imported_from_its_home_module(self):
        tree = ast.parse(Path(__file__).parents[1].joinpath("chat_workflow/tool_handler.py").read_text("utf-8"))
        homes = {
            n.module
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and any(a.name == "APPROVAL_LIFETIME_SECONDS" for a in n.names)
        }
        assert homes == {"services.remote_approval"}


class TestRedisFailureFailsClosed:
    @pytest.mark.asyncio
    async def test_a_client_that_raises_resolves_nothing_instead_of_crashing(self):
        async def _boom():
            raise ConnectionError("down")

        with patch.object(remote_approval, "get_async_redis_client", side_effect=_boom):
            store = RemoteApprovalStore()
            assert await store.consume("a1b2c3") is False
            assert await store.get_delivery("a1b2c3") is None
            assert await store.record_delivery(_DELIVERY) is False
            await store.forget("a1b2c3")
