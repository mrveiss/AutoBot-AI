# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The multi-modal routes work on uploaded content; media given as text is strict base64 (#24529)."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock

import pytest

from multimodal_processor import ModalityType, processor
from tests._multimodal_behaviour_doubles import BASE, install_multimodal_doubles, multimodal_client, result

_IMAGE_BYTES = b"\x89PNG-uploaded"
_AUDIO_BYTES = b"RIFF-uploaded"
_BAD_TEXT = ["not base64!", "some/file.png", "aGVsbG8", ""]
_MEDIA = ["image", "audio"]


@pytest.fixture
def ns(monkeypatch):
    return install_multimodal_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return multimodal_client()


def test_combining_fuses_what_was_computed_from_the_uploaded_bytes(client, ns, monkeypatch) -> None:
    ns.processor.process.side_effect = lambda given: result(given.modality_type)
    ns.processor.fuse_results = processor.fuse_results
    fusion = []
    monkeypatch.setattr(processor, "_combine_results", lambda results: fusion.append(results) or {"confidence": 0.4})
    rerun = AsyncMock()
    monkeypatch.setattr(processor.vision_processor, "process", rerun)
    monkeypatch.setattr(processor.voice_processor, "process", rerun)

    response = client.post(
        f"{BASE}/fusion/combine",
        files={
            "image_file": ("pic.png", _IMAGE_BYTES, "image/png"),
            "audio_file": ("clip.wav", _AUDIO_BYTES, "audio/wav"),
        },
    )

    assert (response.status_code, response.json()["fusion_confidence"]) == (200, 0.4)
    assert [call.args[0].data for call in ns.processor.process.await_args_list] == [_IMAGE_BYTES, _AUDIO_BYTES]
    assert [r.modality_type for r in fusion[0]] == [ModalityType.IMAGE, ModalityType.AUDIO]
    assert rerun.called is False


@pytest.mark.parametrize("modality", _MEDIA)
def test_embedding_content_is_decoded_before_it_is_processed(client, ns, modality) -> None:
    body = {"content": base64.b64encode(_IMAGE_BYTES).decode(), "modality": modality}

    response = client.post(f"{BASE}/embeddings/generate", json=body)

    assert response.status_code == 200
    assert ns.embed.await_args.kwargs["content"] == _IMAGE_BYTES


@pytest.mark.parametrize("modality", _MEDIA)
def test_search_content_is_decoded_before_it_is_processed(client, ns, modality) -> None:
    query = base64.b64encode(_AUDIO_BYTES).decode()

    response = client.post(f"{BASE}/search/cross-modal", json={"query": query, "query_modality": modality})

    assert (response.status_code, response.json()["query"]) == (200, query)
    assert ns.engine.cross_modal_search.await_args.kwargs["query"] == _AUDIO_BYTES


@pytest.mark.parametrize("text", _BAD_TEXT)
@pytest.mark.parametrize("modality", _MEDIA)
def test_text_that_is_not_base64_is_refused_with_a_reason(client, ns, modality, text) -> None:
    embedding = client.post(f"{BASE}/embeddings/generate", json={"content": text, "modality": modality})
    search = client.post(f"{BASE}/search/cross-modal", json={"query": text, "query_modality": modality})

    for response in (embedding, search):
        assert (response.status_code, "base64" in response.json()["detail"]) == (400, True)
    assert (ns.embed.called, ns.engine.cross_modal_search.called) == (False, False)
