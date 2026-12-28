# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23416: prompt compression rebuilds the request; a caller's explicit max_tokens must survive it."""

import pytest

from llm_shared.models import LLMRequest
from llm_shared.optimization.integration import OptimizedLLMMiddleware


@pytest.mark.parametrize("explicit", [False, True])
def test_the_compressed_request_keeps_max_tokens_and_its_explicit_mark(explicit):
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], max_tokens=300, max_tokens_explicit=explicit)
    middleware = OptimizedLLMMiddleware.__new__(OptimizedLLMMiddleware)  # only the pure rebuild is exercised

    rebuilt = middleware._build_compressed_request(request, [{"role": "user", "content": "h"}], 10, 5)

    assert (rebuilt.max_tokens, rebuilt.max_tokens_explicit) == (300, explicit)
