# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The delays, the retried outcomes and cancellation of :func:`retry_rounds` (#17855)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.retry_mechanism import RetryExhaustedError
from services.retry_rounds import retry_rounds


@pytest.mark.asyncio
async def test_every_empty_round_is_retried_with_doubling_delays():
    failures = [ValueError("a"), RuntimeError("b"), ValueError("c"), RuntimeError("last")]
    one_round = AsyncMock(side_effect=[(None, failure) for failure in failures])

    with patch("asyncio.sleep", AsyncMock()) as sleep:
        result, failure = await retry_rounds(one_round, max_attempts=4, base_delay_s=40.0, label="t")

    assert (result, failure) == (None, failures[-1])
    assert [call.args[0] for call in one_round.await_args_list] == [1, 2, 3, 4]
    assert [call.args[0] for call in sleep.await_args_list] == [40.0, 80.0, 160.0]


@pytest.mark.asyncio
async def test_the_first_result_is_returned():
    one_round = AsyncMock(side_effect=[(None, ValueError("x")), ([0.5], None)])

    assert await retry_rounds(one_round, max_attempts=3, base_delay_s=0.0, label="t") == ([0.5], None)
    assert one_round.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [0, False, []])
async def test_an_empty_result_is_a_result(empty):
    one_round = AsyncMock(return_value=(empty, None))

    assert await retry_rounds(one_round, max_attempts=3, base_delay_s=0.0, label="t") == (empty, None)
    assert one_round.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("raised", [KeyError("bug"), asyncio.CancelledError()])
async def test_what_a_round_raises_is_not_retried(raised):
    one_round = AsyncMock(side_effect=raised)

    with pytest.raises(type(raised)):
        await retry_rounds(one_round, max_attempts=3, base_delay_s=0.0, label="t")

    assert one_round.await_count == 1


@pytest.mark.asyncio
async def test_an_inner_retry_that_gave_up_is_not_taken_for_this_one():
    inner = RetryExhaustedError(2, ValueError("inner"))
    one_round = AsyncMock(side_effect=[(None, ValueError("first")), inner])

    with pytest.raises(RetryExhaustedError) as raised:
        await retry_rounds(one_round, max_attempts=2, base_delay_s=0.0, label="t")

    assert raised.value is inner
