# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A speech model is removed only when nothing downloads or uses it (#24022). No Redis, no network."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.coordination import work_claims
from autobot_shared.pinned_model_registry import PinnedFile
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_MODEL
from media.audio import model_download_job as job
from media.audio import model_use, pipeline, speech_models

_LATVIAN = "AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19"


def _model(model_id: str = _LATVIAN) -> speech_models.SpeechModel:
    return speech_models.SpeechModel(model_id, "lv", "Apache-2.0", (PinnedFile("model.safetensors", 3),))


@pytest.fixture
def redis(monkeypatch, tmp_path):
    """A free claim, no in-use mark, and a cache that holds the model, a partial download and a neighbour."""
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    monkeypatch.setattr(work_claims, "try_acquire", AsyncMock(return_value=MagicMock(spec=work_claims.WorkClaim)))
    monkeypatch.setattr(work_claims, "release_scope", AsyncMock())
    client = AsyncMock()
    client.exists.return_value = 0
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    for folder in (speech_models.snapshot_dir(_LATVIAN), speech_models.partial_dir(_LATVIAN)):
        folder.mkdir(parents=True)
        (folder / "model.safetensors").write_bytes(b"one")
    (tmp_path / "models--org--other").mkdir()
    return client


def _files() -> list[str]:
    return sorted(entry.name for entry in speech_models.model_folder(_LATVIAN).iterdir())


def _untouched() -> bool:
    return (speech_models.snapshot_dir(_LATVIAN) / "model.safetensors").is_file()


async def _refusal() -> str:
    with pytest.raises(job.Refused) as refused:
        await job.remove_model(_model())
    assert _untouched()
    return refused.value.code


@pytest.mark.asyncio
async def test_a_removal_deletes_the_model_its_partial_download_and_its_record(redis, tmp_path):
    await job.remove_model(_model())

    assert _files() == sorted([speech_models.FILES_LOCK, speech_models.USE_LOCK])  # the locks stay
    assert not speech_models.partial_dir(_LATVIAN).parent.exists()
    assert (tmp_path / "models--org--other").is_dir()
    redis.delete.assert_awaited_once_with(job._STATE_KEY.format(_LATVIAN))
    work_claims.release_scope.assert_awaited_once()


@pytest.mark.asyncio
async def test_refused_while_the_model_is_downloading(redis, monkeypatch):
    monkeypatch.setattr(work_claims, "try_acquire", AsyncMock(return_value=MagicMock(spec=[])))

    assert await _refusal() == "busy"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "shared", "code"), [(speech_models.FILES_LOCK, False, "busy"), (speech_models.USE_LOCK, True, "in_use")]
)
async def test_refused_while_another_holds_a_lock(redis, name, shared, code):
    lock = speech_models.try_model_lock(_LATVIAN, name, shared=shared)
    try:
        assert await _refusal() == code
    finally:
        os.close(lock)


@pytest.mark.asyncio
async def test_refused_while_the_in_use_mark_is_there(redis):
    redis.exists.return_value = 1

    assert await _refusal() == "in_use"
    redis.exists.assert_awaited_once_with(model_use.mark_key(_LATVIAN))
    redis.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_refused_when_the_in_use_mark_cannot_be_read(redis):
    redis.exists.side_effect = ConnectionError()

    assert await _refusal() == "unavailable"


def test_a_model_the_registry_does_not_name_is_never_deleted(redis, tmp_path):
    with pytest.raises(KeyError):
        speech_models.delete_model_files(_model("org/other"))

    assert (tmp_path / "models--org--other").is_dir()


@pytest.mark.asyncio
async def test_the_default_model_is_not_removed_while_it_is_loaded(redis, monkeypatch):
    monkeypatch.setattr(model_use, "get_redis_client", lambda **_: MagicMock())
    monkeypatch.setattr(model_use, "_locks_of_loaded", {})
    speech_models.model_folder(SPEECH_TO_TEXT_MODEL).mkdir()
    model_use.stays_loaded(pipeline.WHISPER_MODEL)
    try:
        with pytest.raises(job.Refused) as refused:
            await job.remove_model(_model(SPEECH_TO_TEXT_MODEL))
        assert refused.value.code == "in_use"
    finally:
        model_use.no_longer_loaded(SPEECH_TO_TEXT_MODEL)

    await job.remove_model(_model(SPEECH_TO_TEXT_MODEL))


def test_a_load_of_the_default_model_keeps_its_lock(redis, monkeypatch):
    kept = []
    monkeypatch.setattr(model_use, "get_redis_client", lambda **_: MagicMock())
    monkeypatch.setattr(model_use, "stays_loaded", kept.append)
    monkeypatch.setattr(pipeline, "_whisper_pipeline", None)
    monkeypatch.setattr("autobot_shared.pinned_model_registry.load_verified", lambda _repo, _loader: ("pipe",))

    pipeline._attempt_load()

    assert kept == [SPEECH_TO_TEXT_MODEL]
    model_use.forget_pipeline("pipe")
