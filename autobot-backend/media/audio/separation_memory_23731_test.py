# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker separation is refused before it would run out of memory, and the transcript is still made (#23731)."""

import errno
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from media.audio import diarization_service, separation_memory
from media.audio.diarization_loader import REASON_DISK, REASON_MEMORY, SeparationError
from media.audio.disk_reserve import DiskReserveError
from transcriber.draft import run_separation
from transcriber.orchestrator import TranscriberOrchestrator
from voice_processing.providers import TranscriptSegment

_FRAMES = 10


def _segmentations(chunks: int):
    """*chunks* chunks in which the first of three speakers talks alone throughout."""
    data = np.zeros((chunks, _FRAMES, 3), dtype=np.float32)
    data[:, :, 0] = 1.0
    return SimpleNamespace(data=data)


def _service(monkeypatch, pipeline):
    monkeypatch.setattr(diarization_service, "_pyannote_available", True)
    monkeypatch.setattr(diarization_service, "lazy_torch", lambda: SimpleNamespace(from_numpy=lambda array: array))
    service = diarization_service.DiarizationService()
    service._pipeline = pipeline
    return service


def _recording(tmp_path) -> str:
    path = tmp_path / "meeting.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(3200))
    return str(path)


def _pipeline(chunks: int, finished: list):
    def run(_audio, hook, **_kwargs):
        hook("segmentation", None, total=1, completed=1)
        hook("segmentation", _segmentations(chunks))
        finished.append(True)
        return SimpleNamespace(itertracks=lambda yield_label: [(SimpleNamespace(start=0.0, end=1.0), None, "A")])

    return run


@pytest.mark.asyncio
async def test_a_refused_run_leaves_a_complete_transcript_and_says_why(monkeypatch, tmp_path):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: 2**20)
    finished: list = []
    service = _service(monkeypatch, _pipeline(1000, finished))  # about 8 MB of clustering in 1 MB

    result = await run_separation(service, _recording(tmp_path))

    assert not finished  # the run ended at the segmentation step
    assert (result.status, result.reason, result.turns) == ("unavailable", REASON_MEMORY, [])

    said = TranscriptSegment(text="all of it", start_time=0.0, end_time=1.0, confidence=1.0)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    whole = AsyncMock(return_value=SimpleNamespace(provider=None, segments=[said]))
    orchestrator.provider_registry = SimpleNamespace(
        transcribe_with_fallback=whole, external_provider_chosen=lambda: False
    )
    monkeypatch.setattr(orchestrator, "_provider_separates", AsyncMock(return_value=False))
    monkeypatch.setattr(orchestrator, "_diarize", AsyncMock(return_value=result))
    draft = await orchestrator._build_draft({"id": 1}, "a.wav", "auto", None)

    assert [segment.text for segment in draft.segments] == ["all of it"]
    assert draft.separation.reason == REASON_MEMORY


@pytest.mark.asyncio
async def test_a_run_that_fits_is_untouched(monkeypatch, tmp_path):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: 2**30)
    finished: list = []

    result = await run_separation(_service(monkeypatch, _pipeline(1000, finished)), _recording(tmp_path))

    assert finished and result.status == "ran"
    assert [turn.to_tuple() for turn in result.turns] == [("A", 0.0, 1.0)]


@pytest.mark.asyncio
async def test_a_memory_error_gives_the_same_reason(monkeypatch, tmp_path):
    def pipeline(_audio, **_kwargs):
        raise MemoryError

    with pytest.raises(SeparationError) as caught:
        await _service(monkeypatch, pipeline).diarize(_recording(tmp_path))
    assert caught.value.reason == REASON_MEMORY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step, error",
    [
        ("require_disk_reserve", DiskReserveError("no room")),
        ("decode_work_dir", OSError(errno.ENOSPC, "full")),
        ("_mapped_samples", OSError(errno.ENOSPC, "full")),
    ],
    ids=["reserve", "work directory", "waveform file"],
)
async def test_a_full_disk_gives_its_own_reason(monkeypatch, tmp_path, step, error):
    def full(*_args):
        raise error

    monkeypatch.setattr(diarization_service, step, full)

    result = await run_separation(_service(monkeypatch, _pipeline(1, [])), _recording(tmp_path))

    assert (result.status, result.reason) == ("unavailable", REASON_DISK)


def test_only_speakers_alone_long_enough_are_counted():
    data = np.zeros((4, _FRAMES, 3), dtype=np.float32)
    data[0, :2, 0] = 1.0  # alone in exactly the share needed: counted
    data[1, :1, 0] = 1.0  # too short
    data[2, :, 0] = data[2, :, 1] = 1.0  # never alone
    data[3, :5, 0] = 1.0
    data[3, 5:, 2] = 1.0  # two speakers of one chunk, each alone
    assert separation_memory.clustering_sample_count(data) == 3


def test_the_count_runs_across_blocks_of_chunks():
    assert separation_memory.clustering_sample_count(_segmentations(2500).data) == 2500


def test_an_artifact_that_is_not_understood_does_not_stop_the_run(monkeypatch):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: 0)
    separation_memory.separation_memory_hook("segmentation", None)
    separation_memory.separation_memory_hook("segmentation", SimpleNamespace(data=np.zeros((3, 3))))
    separation_memory.separation_memory_hook("embeddings", _segmentations(1000))


def _group(directory, limit: str, current: int, inactive: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "memory.max").write_text(f"{limit}\n", encoding="utf-8")
    (directory / "memory.current").write_text(f"{current}\n", encoding="utf-8")
    (directory / "memory.stat").write_text(f"anon 1\ninactive_file {inactive}\n", encoding="utf-8")


def test_the_tightest_cgroup_limit_is_honoured_and_cache_counts_as_free(tmp_path):
    membership = tmp_path / "cgroup"
    membership.write_text("0::/outer/inner\n", encoding="utf-8")
    _group(tmp_path / "outer", "1000", current=700, inactive=100)
    _group(tmp_path / "outer" / "inner", "max", current=600, inactive=0)
    assert separation_memory.cgroup_headroom_bytes(tmp_path, membership) == 400

    _group(tmp_path / "outer" / "inner", "650", current=600, inactive=0)
    assert separation_memory.cgroup_headroom_bytes(tmp_path, membership) == 50


def test_no_cgroup_limit_means_no_limit(tmp_path):
    membership = tmp_path / "cgroup"
    membership.write_text("0::/\n", encoding="utf-8")
    assert separation_memory.cgroup_headroom_bytes(tmp_path, membership) is None
    assert separation_memory.cgroup_headroom_bytes(tmp_path, tmp_path / "absent") is None
