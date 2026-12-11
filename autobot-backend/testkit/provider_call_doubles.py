# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles for driving ``BaseProvider.chat_completion`` on a fake clock (#21914, #23031).

Shared by the queue-wait and cancel-terminal tests. They live here, not in one test module,
because ``conftest`` stubs ``llm_shared`` with an empty ``__path__``: a sibling test module
cannot be imported relatively from inside that package.
"""

from __future__ import annotations

from typing import AsyncIterator, List

from llm_shared.base_provider import BaseProvider
from llm_shared.models import LLMRequest, LLMResponse

PROVIDER_S = 0.25


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class TimedProvider(BaseProvider):
    """Provider whose call takes ``PROVIDER_S`` of fake time."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__({"max_concurrent_requests": 1})
        self.provider_name = "qwtest-21914"
        self._clock = clock

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self._clock.now += PROVIDER_S
        return LLMResponse(content="ok", provider=self.provider_name)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        yield ""

    async def is_available(self) -> bool:
        return True

    async def list_models(self) -> List[str]:
        return []


class PassthroughBreaker:
    is_rejecting = False

    async def call_async(self, fn):
        return await fn()


class NoRetry:
    async def execute_with_retry(self, fn, provider=None):
        return await fn()


class OpenGate:
    async def evaluate(self, request):
        return None

    async def record(self, request, response):
        return None
