# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One strict decoding rule for media content given as text (#24529)."""

import base64

import pytest

from media.core.pipeline import decode_base64_media
from media.document.pipeline import DocumentPipeline
from media.image.pipeline import ImagePipeline
from media.video.pipeline import VideoPipeline

_PIPELINES = [DocumentPipeline, ImagePipeline, VideoPipeline]
_BAD_TEXT = ["not base64!", "some/file.png", "aGVsbG8", "aGVs bG8=", "ünï", ""]


def test_base64_text_becomes_its_bytes() -> None:
    assert decode_base64_media(base64.b64encode(b"\x00uploaded").decode()) == b"\x00uploaded"


@pytest.mark.parametrize("text", _BAD_TEXT)
def test_other_text_is_refused_with_a_reason(text) -> None:
    with pytest.raises(ValueError, match="base64"):
        decode_base64_media(text)


@pytest.mark.parametrize("text", _BAD_TEXT)
@pytest.mark.parametrize("pipeline", _PIPELINES)
def test_every_pipeline_refuses_the_same_text(pipeline, text) -> None:
    with pytest.raises(ValueError, match="base64"):
        pipeline()._decode_input(text)


@pytest.mark.parametrize("pipeline", _PIPELINES)
def test_short_text_is_judged_as_text(pipeline, tmp_path, monkeypatch) -> None:
    (tmp_path / "upload.bin").write_bytes(b"content")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="base64"):
        pipeline()._decode_input("upload.bin")
