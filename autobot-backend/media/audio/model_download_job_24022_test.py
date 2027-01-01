# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One download at a time, and a model in use is marked (#24022). No Redis, no network."""

from __future__ import annotations

import asyncio
import os
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.coordination import work_claims
from autobot_shared.pinned_model_registry import PinnedFile
from media.audio import model_download_job as job
from media.audio import model_use, pipeline, recorded_model, speech_models

_MODEL = speech_models.SpeechModel("org/model", "lv", "Apache-2.0", ())
_LATVIAN = "AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19"


@pytest.fixture
def claims(monkeypatch, tmp_path):
    """The claim registry, in memory: one holder per scope."""
    held: dict[str, str] = {}

    async def acquire(scope, *, agent_id, **_):
        if scope in held:
            return MagicMock(spec=[])  # a conflict
        held[scope] = agent_id
        return MagicMock(spec=work_claims.WorkClaim)

    async def release(scope, *, agent_id, **_):
        return held.pop(scope, None) is not None

    monkeypatch.setattr(work_claims, "try_acquire", acquire)
    monkeypatch.setattr(work_claims, "release_scope", release)
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=AsyncMock()))
    monkeypatch.setattr(job, "installed", lambda _id: False)
    monkeypatch.setattr(job, "cache_writable", lambda: True)
    monkeypatch.setattr(job, "free_bytes", lambda: 10**12)
    monkeypatch.setattr(job, "present_bytes", lambda _model: 0)
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    return held


def _not_run(coro, *, name):
    coro.close()  # the lock handed to it stays held until the test process closes it


@pytest.mark.asyncio
async def test_a_second_worker_cannot_start_the_same_download(claims, monkeypatch):
    monkeypatch.setattr(job, "fire_and_forget", _not_run)
    await job.start_download(_MODEL)
    with pytest.raises(job.Refused) as refused:
        await job.start_download(_MODEL)
    assert refused.value.code == "busy"


@pytest.mark.asyncio
async def test_a_download_whose_process_is_gone_reads_stopped(claims, monkeypatch):
    client = AsyncMock()
    client.hgetall.return_value = {"state": "downloading", "done": "5"}
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    monkeypatch.setattr(work_claims, "list_claims", AsyncMock(return_value=[]))
    monkeypatch.setattr(job, "present_bytes", lambda _model: 7)
    assert await job.status(_MODEL) == {"state": "stopped", "done_bytes": 7, "error": ""}


def test_the_in_use_mark_expires_by_itself(monkeypatch, tmp_path):
    marked = threading.Event()
    client = MagicMock()
    client.set.side_effect = lambda *_, **__: marked.set()
    monkeypatch.setattr(model_use, "get_redis_client", lambda **_: client)
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    with model_use.holding(_LATVIAN):
        assert marked.wait(timeout=5)
    assert client.set.call_args.kwargs["ex"] > 0
    client.delete.assert_not_called()


@pytest.mark.asyncio
async def test_the_file_lock_stops_a_second_writer_whose_claim_lapsed(claims, monkeypatch):
    monkeypatch.setattr(job, "fire_and_forget", _not_run)
    await job.start_download(_MODEL)
    claims.clear()  # the first worker's claim lapsed, its process still writes
    with pytest.raises(job.Refused) as refused:
        await job.start_download(_MODEL)
    assert refused.value.code == "busy"


@pytest.mark.asyncio
async def test_a_download_that_cannot_renew_its_claim_stops_and_writes_no_state(claims, monkeypatch):
    client = AsyncMock()
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    monkeypatch.setattr(job, "_BEAT_SECONDS", 0.01)
    monkeypatch.setattr(job, "CLAIM_TTL_SECONDS", 0.1)
    monkeypatch.setattr(work_claims, "renew", AsyncMock(side_effect=ConnectionError()))
    ended = asyncio.Event()

    async def silent(_model, _report, _confirm):
        try:
            await asyncio.Event().wait()  # nothing arrives, so no checkpoint is reached
        finally:
            ended.set()

    monkeypatch.setattr(job, "download_model", silent)
    lock = os.open(os.devnull, os.O_RDONLY)
    await asyncio.wait_for(job._run(_MODEL, "owner", lock), timeout=5)
    assert ended.is_set()
    client.hset.assert_not_called()


@pytest.mark.asyncio
async def test_the_free_space_asked_for_includes_the_reserve(claims, monkeypatch):
    model = speech_models.SpeechModel("org/model", "lv", "Apache-2.0", (PinnedFile("a", 100),))
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "50")
    monkeypatch.setattr(job, "free_bytes", lambda: 149)
    with pytest.raises(job.Refused) as refused:
        await job.start_download(model)
    assert refused.value.code == "disk_full"


def test_a_model_that_cannot_be_removed_is_not_marked(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(model_use, "get_redis_client", lambda **_: client)
    with model_use.holding("openai/whisper-small"):
        pass
    client.set.assert_not_called()


@pytest.mark.asyncio
async def test_a_request_cancelled_before_the_hand_over_leaves_no_claim_or_lock(claims, monkeypatch):
    client = AsyncMock()
    client.hset.side_effect = asyncio.CancelledError()
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    with pytest.raises(asyncio.CancelledError):
        await job.start_download(_MODEL)
    assert not claims
    lock = speech_models.try_model_lock(_MODEL.model_id, speech_models.FILES_LOCK)
    assert lock is not None
    os.close(lock)


@pytest.fixture
def files(monkeypatch, tmp_path):
    """A cached model folder of one weight file, and nothing remembered about it."""
    weights = tmp_path / "snapshot" / "model.safetensors"
    weights.parent.mkdir()
    weights.write_bytes(b"one")
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    monkeypatch.setattr(recorded_model, "cached_snapshot", lambda _id: str(weights.parent))
    monkeypatch.setattr(recorded_model, "_failed_stamps", {})
    speech_models.model_folder(_LATVIAN).mkdir()
    return weights


@pytest.mark.asyncio
async def test_a_model_that_failed_its_check_can_be_downloaded_again_until_replaced(claims, monkeypatch, files):
    client = AsyncMock()
    client.hgetall.return_value = {}
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    monkeypatch.setattr(job, "installed", lambda _id: True)
    monkeypatch.setattr(job, "fire_and_forget", _not_run)
    model = speech_models.SpeechModel(_LATVIAN, "lv", "Apache-2.0", ())
    recorded_model.mark_damaged(_LATVIAN)

    assert (await job.status(model))["error"] == "checksum"
    await job.start_download(model)

    os.utime(files, ns=(1, 1))  # what a download publishes
    assert (await job.status(model))["state"] == "installed"


def test_a_remembered_failed_check_is_dropped_when_the_files_change(monkeypatch, files):
    error = RuntimeError("tampered")
    model_id = pipeline.WHISPER_MODEL
    recorded_model.mark_damaged(model_id)

    assert recorded_model.still_failing(model_id, error) is error
    os.utime(files, ns=(1, 1))
    assert recorded_model.still_failing(model_id, error) is None


@pytest.mark.asyncio
async def test_a_stop_names_the_download_it_was_asked_of(claims, monkeypatch):
    client = AsyncMock()
    client.hget.side_effect = lambda _key, field: {"job": "first", "state": "downloading"}[field]
    monkeypatch.setattr(job, "_redis", AsyncMock(return_value=client))
    monkeypatch.setattr(job, "_held", AsyncMock(return_value=True))

    await job.request_stop(_MODEL.model_id)

    assert client.hset.call_args.args[1:] == ("stop", "first")
    client.hget.side_effect = lambda _key, _field: "first"
    assert await job._stop_asked(_MODEL, "first") is True
    assert await job._stop_asked(_MODEL, "second") is False


def test_a_partial_file_counts_over_a_damaged_one(monkeypatch, tmp_path):
    monkeypatch.setattr(speech_models, "model_cache_root", lambda: tmp_path)
    model = speech_models.SpeechModel(_LATVIAN, "lv", "Apache-2.0", (PinnedFile("w", 100),))
    final = speech_models.snapshot_dir(_LATVIAN) / "w"
    part = speech_models.partial_dir(_LATVIAN) / "w"
    for path, size in ((final, 10), (part, 60)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)

    assert speech_models.present_bytes(model) == 60
