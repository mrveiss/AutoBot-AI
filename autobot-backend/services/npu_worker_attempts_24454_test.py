# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker that hangs leaves the next one time to answer, within the caller's limit (#24454)."""

import asyncio
import runpy
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared import egress_allowlist
from services import npu_worker_manager, npu_worker_routing
from services.npu_client import NPUClient

_HUNG, _HEALTHY = "http://hung:1", "http://healthy:1"
_LIMIT_S = 0.6


async def _hang_or_answer(url: str, seconds: float) -> dict:
    if url == _HUNG:
        await asyncio.wait_for(asyncio.Event().wait(), seconds)
    return {"from": url}


async def test_a_hung_worker_is_followed_by_a_healthy_one_within_the_limit():
    async def _post(url, _request, seconds):
        return await _hang_or_answer(url, seconds)

    started = time.monotonic()
    with (
        patch.object(npu_worker_routing, "npu_worker_urls", AsyncMock(return_value=[_HUNG, _HEALTHY])),
        patch.object(npu_worker_routing, "_post_inference", _post),
    ):
        result = await npu_worker_routing.post_inference_with_failover(_HUNG, {}, _LIMIT_S)

    assert result == {"from": _HEALTHY}
    assert time.monotonic() - started < _LIMIT_S


async def test_embeddings_reach_the_healthy_worker_too():
    client = NPUClient()

    async def _embed(url, _texts, _model, _use_cache, seconds):
        try:
            return await _hang_or_answer(url, seconds)
        except asyncio.TimeoutError:
            return None  # as _embed_on_worker answers a request that ran out of time

    with (
        patch("services.npu_client.BATCH_TIMEOUT", _LIMIT_S),
        patch.object(client, "_worker_urls", AsyncMock(return_value=[_HUNG, _HEALTHY])),
        patch.object(client, "_embed_on_worker", _embed),
    ):
        assert await client.generate_embeddings(["a"], model_name="m") == {"from": _HEALTHY}


def test_a_single_worker_gets_all_the_time():
    assert [seconds for _, seconds in npu_worker_routing.worker_attempts([_HEALTHY], 60)] == [pytest.approx(60, abs=1)]


def test_a_connection_has_a_limit_of_its_own():
    assert (npu_worker_routing.attempt_timeout(40).total, npu_worker_routing.attempt_timeout(40).sock_connect) == (
        40,
        5,
    )
    assert npu_worker_routing.attempt_timeout(2).sock_connect == 2


@pytest.mark.parametrize("value", ["nan", "inf", "0"])
def test_a_connection_limit_that_is_no_time_gives_the_default(monkeypatch, value):
    monkeypatch.setenv("AUTOBOT_NPU_CONNECT_TIMEOUT_SECONDS", value)

    with patch.object(egress_allowlist, "register_internal_origin_provider"):  # the copy registers nothing
        fresh = runpy.run_path(npu_worker_routing.__file__, run_name="routing_copy")

    assert fresh["_CONNECT_LIMIT_S"] == 5.0


@pytest.mark.parametrize(
    ("second", "expected"),
    [("http://WORKER:80/", [60, 60]), ("http://worker/other", [40, 60])],
    ids=["the-same-worker-respelled", "another-base-path"],
)
def test_a_second_spelling_of_one_worker_is_no_backup(second, expected):
    given = [seconds for _, seconds in npu_worker_routing.worker_attempts(["http://worker", second], 60)]

    assert given == [pytest.approx(seconds, abs=1) for seconds in expected]


def _registry(*urls: str) -> SimpleNamespace:
    """A worker registry that found the workers at *urls* healthy."""
    workers = [
        SimpleNamespace(
            config=SimpleNamespace(url=url, priority=number),
            status=SimpleNamespace(status="online", current_load=0),
        )
        for number, url in enumerate(urls)
    ]
    return SimpleNamespace(get_healthy_workers_sorted=AsyncMock(return_value=workers))


@pytest.mark.parametrize(
    ("registered", "expected"),
    [
        ((), [60]),
        ((_HEALTHY,), [60, 60]),
        ((_HEALTHY, _HUNG), [40, 60, 60]),
    ],
    ids=["before-the-first-health-read", "one-worker-spelled-twice", "two-usable-workers"],
)
async def test_only_a_healthy_registered_worker_behind_shortens_an_attempt(registered, expected):
    npu_worker_manager.get_worker_manager.set_for_test(_registry(*registered))
    try:
        urls = await npu_worker_routing.npu_worker_urls("http://also-healthy:1")
    finally:
        npu_worker_manager.get_worker_manager.set_for_test(None)

    given = [seconds for _, seconds in npu_worker_routing.worker_attempts(urls, 60)]

    assert given == [pytest.approx(seconds, abs=1) for seconds in expected]
