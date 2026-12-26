# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Pyannote Speaker Diarization Service
# Issue #9044: Speaker diarization for transcription pipeline

"""Pyannote service for speaker diarization (lazy-loaded, CPU-based)."""

import asyncio
import contextlib
import errno
import os
import wave
from typing import Any, Iterator, List, Optional, Tuple

import numpy as np

from autobot_shared.logging_manager import get_logger
from llm_shared.torch_loader import lazy_torch, modules_available
from media.audio.diarization_loader import (
    REASON_DISK,
    REASON_ERROR,
    REASON_LIBRARY_MISSING,
    REASON_MEMORY,
    SeparationError,
    load_pipeline,
)
from media.audio.disk_reserve import DiskReserveError, require_disk_reserve
from media.audio.separation_memory import separation_memory_hook
from media.audio.wav_reader import open_wav
from media.audio.work_dir import decode_work_dir

logger = get_logger(__name__)

# Pyannote is optional and heavy (it imports torch): imported on first load only, by diarization_loader.
# Top-level name: find_spec on a dotted name imports the parent package, pulling pyannote in at API import.
_pyannote_available = modules_available("pyannote")
if not _pyannote_available:
    logger.warning("Pyannote not available. Install with: pip install -r requirements-media.txt")


class SpeakerSegment:
    """Speaker segment with label and timestamps."""

    def __init__(self, speaker_label: str, start_time: float, end_time: float):
        """Initialize speaker segment.

        Args:
            speaker_label: Speaker identifier (e.g., "SPEAKER_00")
            start_time: Segment start time in seconds
            end_time: Segment end time in seconds
        """
        self.speaker_label = speaker_label
        self.start_time = start_time
        self.end_time = end_time

    def to_tuple(self) -> Tuple[str, float, float]:
        """Convert to tuple format.

        Returns:
            (speaker_label, start_time, end_time)
        """
        return (self.speaker_label, self.start_time, self.end_time)

    def to_dict(self) -> dict:
        """Convert to dictionary format.

        Returns:
            Dictionary with speaker_label, start_time, end_time
        """
        return {
            "speaker_label": self.speaker_label,
            "start_time": self.start_time,
            "end_time": self.end_time,
        }


class SpeakerTurns(list):
    """The turns as heard, overlaps included; ``exclusive`` holds them with one speaker at a time (pyannote 4)."""

    exclusive: Optional[List[SpeakerSegment]] = None


class DiarizationService:
    """Service for speaker diarization using Pyannote."""

    def __init__(self, model_name: str = "pyannote/speaker-diarization-community-1"):
        """Initialize diarization service.

        Args:
            model_name: Pyannote model identifier, registered in the pinned-model registry
        """
        self.model_name = model_name
        self._pipeline: Optional[Any] = None

    def _load_pipeline(self) -> Any:
        """Lazy-load Pyannote pipeline. BLOCKING on first use.

        Raises:
            SeparationError: library missing, token or licence refused, or the load failed
        """
        if not _pyannote_available:
            raise SeparationError(
                REASON_LIBRARY_MISSING, "Pyannote not available. Install with: pip install -r requirements-media.txt"
            )
        if self._pipeline is None:
            logger.info("Loading Pyannote pipeline: %s", self.model_name)
            self._pipeline = load_pipeline(self.model_name)
            logger.info("Pyannote pipeline loaded successfully")
        return self._pipeline

    async def diarize(
        self,
        audio_path: str,
        min_speakers: Optional[int] = None,
        max_speakers: Optional[int] = None,
    ) -> List[SpeakerSegment]:
        """Perform speaker diarization on audio file.

        Args:
            audio_path: Path to audio file (WAV format recommended)
            min_speakers: Minimum number of speakers (optional)
            max_speakers: Maximum number of speakers (optional)

        Returns:
            List of SpeakerSegment objects with (speaker_label, start_time, end_time)

        Raises:
            SeparationError: If separation cannot run or fails
        """
        try:
            pipeline = await asyncio.to_thread(self._load_pipeline)
            logger.info("Running diarization on: %s", audio_path)
            # Run diarization in thread to avoid blocking event loop
            diarization = await asyncio.to_thread(
                self._run_diarization, pipeline, audio_path, min_speakers, max_speakers
            )

            # Convert to speaker segments
            segments = SpeakerTurns(_segments_of(_annotation_of(diarization)))
            exclusive = getattr(diarization, "exclusive_speaker_diarization", None)
            if exclusive is not None and not hasattr(diarization, "itertracks"):
                segments.exclusive = _segments_of(exclusive)

            logger.info(
                f"Diarization complete: {len(segments)} segments, "
                f"{len(set(s.speaker_label for s in segments))} speakers"
            )

            return segments

        except SeparationError:
            raise
        except DiskReserveError as exc:
            logger.error("Diarization has no disk space: %s", exc)
            raise SeparationError(REASON_DISK, "Not enough free disk space to separate the speakers") from exc
        except MemoryError as exc:
            logger.error("Diarization ran out of memory")
            raise SeparationError(REASON_MEMORY, "Diarization ran out of memory") from exc
        except Exception as exc:
            logger.error("Diarization failed: %s", exc)
            raise SeparationError(REASON_ERROR, f"Diarization failed: {type(exc).__name__}") from exc

    def _run_diarization(
        self,
        pipeline: Any,
        audio_path: str,
        min_speakers: Optional[int],
        max_speakers: Optional[int],
    ) -> Any:
        """Run diarization (blocking, called via asyncio.to_thread).

        Args:
            pipeline: Pyannote Pipeline instance
            audio_path: Path to audio file
            min_speakers: Minimum speakers
            max_speakers: Maximum speakers

        Returns:
            Pyannote Annotation object
        """
        kwargs = {}
        if min_speakers is not None:
            kwargs["min_speakers"] = min_speakers
        if max_speakers is not None:
            kwargs["max_speakers"] = max_speakers

        with _audio_input(audio_path) as audio:
            return pipeline(audio, hook=separation_memory_hook, **kwargs)


def _annotation_of(output: Any) -> Any:
    """pyannote 4.x returns an object holding the annotation; 3.x returned the annotation itself."""
    return output if hasattr(output, "itertracks") else output.speaker_diarization


def _segments_of(annotation: Any) -> List["SpeakerSegment"]:
    return [
        SpeakerSegment(speaker_label=speaker, start_time=turn.start, end_time=turn.end)
        for turn, _, speaker in annotation.itertracks(yield_label=True)
    ]


#: Frames read at a time while the waveform is filled.
_BLOCK_FRAMES = 65536


@contextlib.contextmanager
def _audio_input(audio_path: str) -> Iterator[Any]:
    """A 16-bit PCM WAV as a waveform, so decoding does not depend on torchcodec; else the path.

    The samples are memory-mapped from a file in the media work directory, so they need not stay in memory. The file
    is removed on exit.
    """
    try:
        source = open_wav(audio_path)
    except (wave.Error, EOFError, OSError):
        yield audio_path
        return
    with source:
        frame_bytes = max(1, source.getnchannels() * source.getsampwidth())
        total = min(source.getnframes(), os.path.getsize(audio_path) // frame_bytes)  # a header may claim more
        if source.getsampwidth() != 2 or total <= 0:
            yield audio_path
            return
        with decode_work_dir() as work_dir:
            samples = _float_samples(source, os.path.join(work_dir, "waveform.f32"), total)
            yield {"waveform": lazy_torch().from_numpy(samples), "sample_rate": source.getframerate()}


def _mapped_samples(path: str, channels: int, total: int) -> "np.ndarray":
    """A writable ``(channels, total)`` float32 array backed by the file *path*, its disk space taken now."""
    size = channels * total * np.dtype(np.float32).itemsize
    require_disk_reserve(os.path.dirname(path), size)
    with open(path, "wb") as handle:
        try:
            os.posix_fallocate(handle.fileno(), 0, size)  # a full disk fails here, not at a later write to the map
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
            raise DiskReserveError("Not enough free disk space for this recording") from exc
    return np.asarray(np.memmap(path, dtype=np.float32, mode="r+", shape=(channels, total)))


def _float_samples(source: "wave.Wave_read", path: str, total: int) -> "np.ndarray":
    """``(channels, frames)`` float32 samples in the file *path*, filled block by block.

    pyannote takes the whole recording, so the file grows with its length (4 bytes a sample).
    """
    channels, filled = source.getnchannels(), 0
    samples = _mapped_samples(path, channels, total)
    while filled < total:
        block = np.frombuffer(source.readframes(min(_BLOCK_FRAMES, total - filled)), dtype="<i2")
        frames = block.size // channels
        if not frames:
            break  # the file ends before its header says
        samples[:, filled : filled + frames] = block[: frames * channels].reshape(-1, channels).T
        samples[:, filled : filled + frames] /= 32768.0
        filled += frames
    return samples[:, :filled]


# Singleton instance
_diarization_service: Optional[DiarizationService] = None


def get_diarization_service() -> DiarizationService:
    """Get or create diarization service singleton.

    Returns:
        DiarizationService instance
    """
    global _diarization_service
    if _diarization_service is None:
        _diarization_service = DiarizationService()
    return _diarization_service


def is_diarization_available() -> bool:
    """Check if Pyannote is available.

    Returns:
        True if Pyannote is installed and available
    """
    return _pyannote_available
