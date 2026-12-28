# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stand-in for what a modality processor returns, for the benchmarks of ``MultiModalProcessor.process``."""

from unittest.mock import Mock

from multimodal_processor import ModalityType, MultimodalProcessingIntent

# #15409: the state in which the budgets of `MultiModalProcessor.process` were measured. A breach names it: when the
# state has changed, the budget is measured anew; when it has not, the code got slower.
PROCESS_CALIBRATED_UNDER = (
    "the context processor and _store_result are mocked, so no model and no disk (#13162, #15232)"
)


def mock_processed_result(processing_time: float) -> Mock:
    """A Mock shaped like a completed MultimodalResult, shared by the
    processor.process() benchmarks. #16990: metadata={} is required --
    processor.py writes result.metadata["persisted"] = ... (#15234), and a
    plain Mock's auto-generated `.metadata` has no __setitem__.

    `Mock`, not `MagicMock`: a MagicMock satisfies that reason for free and every test
    still passes, but it absorbs the write silently -- a processor that stops recording
    `persisted`, or records it on the wrong object, would then read exactly like one
    that does it right. Swapping to MagicMock to clear a new attribute error buys green
    and spends the assertion; add the attribute instead."""
    return Mock(
        success=True,
        confidence=0.8,
        processing_time=processing_time,
        result_data={"decision": "test"},
        modality_type=ModalityType.TEXT,
        intent=MultimodalProcessingIntent.DECISION_MAKING,
        result_id="test",
        metadata={},
    )
