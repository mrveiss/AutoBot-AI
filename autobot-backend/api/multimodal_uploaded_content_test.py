# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The multi-modal routes work on uploaded content; media given as text is strict base64 (#24529)."""

from __future__ import annotations

import base64
import dataclasses

import pytest

from media.audio.disk_reserve import DiskReserveError
from media.embedding_input import REFUSED_MEDIA_TEXT, RefusedMediaError
from multimodal_processor import ModalityType, processor
from tests._multimodal_behaviour_doubles import BASE, install_multimodal_doubles, multimodal_client, result

_IMAGE_BYTES = b"\x89PNG-uploaded"
_AUDIO_BYTES = b"RIFF-uploaded"
_BAD_TEXT = ["not base64!", "some/file.png", "aGVsbG8", ""]
_MEDIA = ["image", "audio"]
_FUSABLE = {
    ModalityType.IMAGE: ({"clip_features": [[0.1] * 512]}, 0.8),
    ModalityType.AUDIO: ({"audio_embedding": [0.2] * 512}, 0.6),
}


@pytest.fixture
def ns(monkeypatch):
    return install_multimodal_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return multimodal_client()


def _with_embedding(given):
    data, confidence = _FUSABLE[given.modality_type]
    return dataclasses.replace(result(given.modality_type), result_data=data, confidence=confidence)


def test_combining_fuses_what_was_computed_from_the_uploaded_bytes(client, ns) -> None:
    ns.processor.process.side_effect = _with_embedding
    ns.processor.fuse_results = processor.fuse_results  # the real attention fusion

    response = client.post(
        f"{BASE}/fusion/combine",
        files={
            "image_file": ("pic.png", _IMAGE_BYTES, "image/png"),
            "audio_file": ("clip.wav", _AUDIO_BYTES, "audio/wav"),
        },
    )

    assert response.status_code == 200
    fused = response.json()["fusion_result"]
    assert (fused["fusion_type"], fused["modalities_fused"]) == ("attention_based", ["image", "audio"])
    assert all(isinstance(share, float) for share in fused["modality_contributions"].values())
    assert response.json()["fusion_confidence"] == pytest.approx(0.7)
    assert [call.args[0].data for call in ns.processor.process.await_args_list] == [_IMAGE_BYTES, _AUDIO_BYTES]


_REFUSED_ANSWERS = [
    (RefusedMediaError(), 400, REFUSED_MEDIA_TEXT),
    (DiskReserveError("internal detail"), 507, DiskReserveError.user_message),
]


@pytest.mark.parametrize(("error", "status", "detail"), _REFUSED_ANSWERS, ids=["content", "disk"])
def test_refused_content_is_answered_in_fixed_words(client, ns, error, status, detail) -> None:
    ns.embed.side_effect = ns.engine.cross_modal_search.side_effect = error
    body = base64.b64encode(_AUDIO_BYTES).decode()

    embedding = client.post(f"{BASE}/embeddings/generate", json={"content": body, "modality": "audio"})
    search = client.post(f"{BASE}/search/cross-modal", json={"query": body, "query_modality": "audio"})

    for response in (embedding, search):
        assert (response.status_code, response.json()["detail"]) == (status, detail)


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
