# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared helpers of the causal subsystem keep one body (#22561).

Split out of test_causal_inference_engine.py, a grandfathered file that may only shrink.
"""

from unittest.mock import AsyncMock

import pytest

from services.causal_inference_engine import CausalInferenceEngine
from services.root_cause_analyzer import RootCauseReport


class TestSharedHelpersHaveOneBody:
    """The causal subsystem keeps one body for event serialisation and lazy Redis init (#22561)."""

    def test_report_event_to_dict_is_the_root_cause_report_body(self):
        from services.causal_inference_models import CausalAnalysisReport

        assert CausalAnalysisReport._event_to_dict is RootCauseReport._event_to_dict
        assert CausalAnalysisReport._event_to_dict(None) is None

    @pytest.mark.asyncio
    async def test_engine_and_analyzer_initialise_through_the_shared_function(self, monkeypatch):
        from services.root_cause_analyzer import RootCauseAnalyzer

        client = AsyncMock()
        monkeypatch.setattr("services.root_cause_analyzer.get_async_redis_client", AsyncMock(return_value=client))
        monkeypatch.setattr("services.root_cause_analyzer.TemporalSearchService", lambda c: ("temporal", c))
        for owner in (CausalInferenceEngine(), RootCauseAnalyzer()):
            await owner._ensure_initialized()
            assert owner.redis_client is client
            assert owner.temporal_service == ("temporal", client)
