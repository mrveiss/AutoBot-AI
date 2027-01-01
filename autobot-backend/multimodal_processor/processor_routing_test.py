# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which modality processor the unified processor hands an input to (#24445).

The routing is real; the three modality processors, which load models, are replaced.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from multimodal_processor.models import ModalityType, MultiModalInput, MultimodalProcessingIntent
from multimodal_processor.processor import MultiModalProcessor

_PROCESSORS = ("vision_processor", "voice_processor", "context_processor")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "modality, chosen",
    [
        (ModalityType.TEXT, "context_processor"),
        (ModalityType.IMAGE, "vision_processor"),
        (ModalityType.VIDEO, "vision_processor"),
        (ModalityType.AUDIO, "voice_processor"),
    ],
)
async def test_an_input_goes_to_the_processor_of_its_modality_only(modality, chosen):
    processor = MultiModalProcessor.__new__(MultiModalProcessor)
    for name in _PROCESSORS:
        setattr(processor, name, SimpleNamespace(process=AsyncMock(return_value=name)))
    given = MultiModalInput(
        input_id="i-1",
        modality_type=modality,
        intent=MultimodalProcessingIntent.DECISION_MAKING,
        data="data",
    )

    assert await processor._route_to_processor(given) == chosen

    awaited = [name for name in _PROCESSORS if getattr(processor, name).process.await_count]
    assert awaited == [chosen]
