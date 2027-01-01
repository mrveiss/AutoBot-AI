# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Four media pipelines wrap their analysis through one method (#24526)."""

from unittest.mock import AsyncMock, patch

import pytest

from media.core.types import MediaInput, MediaType, ProcessingIntent
from media.document.pipeline import DocumentPipeline
from media.image.pipeline import ImagePipeline
from media.link.pipeline import LinkPipeline
from media.video.pipeline import VideoPipeline


@pytest.mark.parametrize(
    ("cls", "media_type"),
    [
        (DocumentPipeline, MediaType.DOCUMENT),
        (ImagePipeline, MediaType.IMAGE),
        (VideoPipeline, MediaType.VIDEO),
        (LinkPipeline, MediaType.LINK),
    ],
    ids=["document", "image", "video", "link"],
)
async def test_the_result_carries_the_analysis_and_its_score(cls, media_type):
    pipeline = cls()
    media_input = MediaInput(media_id="m1", media_type=media_type, intent=ProcessingIntent.ANALYSIS, data=b"x")
    with (
        patch.object(pipeline, "_analyze", AsyncMock(return_value={"k": 1})),
        patch.object(pipeline, "_calculate_confidence", return_value=0.25),
    ):
        result = await pipeline._process_impl(media_input)

    assert result.result_id == f"{cls.PIPELINE_NAME}_m1"
    assert (result.success, result.confidence, result.result_data) == (True, 0.25, {"k": 1})
    assert (result.media_id, result.media_type, result.intent) == ("m1", media_type, media_input.intent)
