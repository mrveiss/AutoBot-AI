# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The single homes of bodies that used to be copied between files (#18132)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents.nmap_output import parse_open_tcp_ports
from autobot_shared.redis_mixin import AsyncRedisAttributeMixin, AsyncRedisOverrideMixin
from llm_shared.tiered_routing.base_strategy import complexity_candidates

_FACTORY = "autobot_shared.redis_client.get_async_redis_client"


class _Holder(AsyncRedisAttributeMixin):
    def __init__(self, redis_client=None):
        self.redis_client = redis_client


class _Overridable(AsyncRedisOverrideMixin):
    def __init__(self, _redis=None):
        self._redis = _redis


@pytest.mark.asyncio
async def test_attribute_mixin_creates_the_client_once():
    client = object()
    with patch(_FACTORY, AsyncMock(return_value=client)) as factory:
        holder = _Holder()
        await holder._ensure_redis()
        await holder._ensure_redis()
    assert holder.redis_client is client
    factory.assert_awaited_once()


@pytest.mark.asyncio
async def test_override_mixin_prefers_the_injected_client_and_never_caches():
    injected, shared = object(), object()
    with patch(_FACTORY, AsyncMock(return_value=shared)):
        assert await _Overridable(injected)._get_redis() is injected
        holder = _Overridable()
        assert await holder._get_redis() is shared
    assert holder._redis is None


@pytest.mark.asyncio
async def test_override_mixin_returns_none_while_redis_is_unavailable():
    with patch(_FACTORY, AsyncMock(side_effect=ConnectionError("down"))):
        assert await _Overridable()._get_redis() is None


def test_nmap_parser_keeps_open_tcp_lines_only():
    output = "PORT STATE SERVICE\n22/tcp open ssh\n53/udp open domain\n80/tcp closed http\n"
    output += "443/tcp open|filtered https\n1194/tcp closed openvpn\n"
    assert parse_open_tcp_ports(output) == [{"port": "22", "state": "open", "service": "ssh"}]


@pytest.mark.parametrize(
    "trivial,simple,expected", [(True, False, ["s", "c"]), (False, True, ["s", "c"]), (False, False, ["c"])]
)
def test_complexity_candidates(trivial, simple, expected):
    models = SimpleNamespace(simple="s", complex="c")
    complexity = SimpleNamespace(is_trivial=trivial, is_simple=simple)
    assert complexity_candidates(models, complexity) == expected
