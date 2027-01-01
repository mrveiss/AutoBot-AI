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
import os
import wave
from typing import Any, Iterator, List, Optional, Tuple

import numpy as np

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from llm_shared.torch_loader import lazy_torch, modules_available
from media.audio.cpu_fallback import free_gpu_memory
from media.audio.diarization_loader import (
    REASON_DISK,
    REASON_ERROR,
    REASON_LIBRARY_MISSING,
    REASON_MEMORY,
    SeparationError,
    load_pipeline,
)
from media.audio.disk_reserve import DiskReserveError, full_disk_is_a_reserve_error, require_disk_reserve
from media.audio.separation_memory import lacked_memory, separation_memory_hook
from media.audio.speaker_windows import Window, WindowOutput, combine, plan_windows, read_window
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
    #: How the separation was done: windows and settings (#23944).
    method: Optional[dict] = None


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
        """Separate *audio_path* into speaker turns; in windows only when it does not fit in memory (#23944).

        Args:
            audio_path: Path to audio file (WAV format recommended)
            min_speakers: Minimum number of speakers in the whole recording (optional)
            max_speakers: Maximum number of speakers in the whole recording (optional)

        Raises:
            SeparationError: If separation cannot run or fails
        """
        try:
            segments = await self._separate(audio_path, min_speakers, max_speakers)
        except SeparationError:
            raise
        except Exception as exc:
            raise _separation_error(exc) from exc
        speakers = len({s.speaker_label for s in segments})
        logger.info("Diarization complete: %d segments, %d speakers", len(segments), speakers)
        return segments

    async def _separate(self, audio_path: str, minimum: Optional[int], maximum: Optional[int]) -> SpeakerTurns:
        """The whole recording in one run, as long as that fits in memory."""
        pipeline = await asyncio.to_thread(self._load_pipeline)
        logger.info("Running diarization on: %s", audio_path)
        # Fits: 8*N^2 bytes (distances and linkage's copy), N counted after segmentation (separation_memory.py).
        # The length alone gives no N, so the whole run is tried; it is refused before that memory is taken.
        try:
            segments = await self._separate_whole(pipeline, audio_path, minimum, maximum)
        except Exception as exc:
            settings = _window_settings()
            windows = await asyncio.to_thread(_windows_of, audio_path, settings) if lacked_memory(exc) else []
            if len(windows) < 2:
                raise
            logger.warning("No memory for one run over the recording; separating %d windows", len(windows))
        else:
            segments.method = {"windows": 1}
            return segments
        # The except block has ended, so nothing holds the failed run's arrays: release them before the windows.
        await asyncio.to_thread(free_gpu_memory)
        return await self._separate_windows(pipeline, audio_path, windows, (minimum, maximum), settings)

    async def _separate_whole(
        self, pipeline: Any, audio_path: str, min_speakers: Optional[int], max_speakers: Optional[int]
    ) -> SpeakerTurns:
        """The recording in one run of the pipeline, off the event loop."""
        diarization = await asyncio.to_thread(self._run_diarization, pipeline, audio_path, min_speakers, max_speakers)
        segments = SpeakerTurns(_segments_of(_annotation_of(diarization)))
        exclusive = getattr(diarization, "exclusive_speaker_diarization", None)
        if exclusive is not None and not hasattr(diarization, "itertracks"):
            segments.exclusive = _segments_of(exclusive)
        return segments

    async def _separate_windows(
        self,
        pipeline: Any,
        audio_path: str,
        windows: List[Window],
        limits: Tuple[Optional[int], Optional[int]],
        settings: dict,
    ) -> SpeakerTurns:
        """Every window in turn, then their speakers linked. One failed window fails the whole separation."""
        outputs = await self._window_outputs(pipeline, audio_path, windows, limits[1])
        linked = await asyncio.to_thread(
            combine, windows, outputs, distance=settings["link_distance"], minimum=limits[0], maximum=limits[1]
        )
        segments = SpeakerTurns(SpeakerSegment(*turn) for turn in linked.turns)
        if linked.exclusive is not None:
            segments.exclusive = [SpeakerSegment(*turn) for turn in linked.exclusive]
        counts = {"speakers": linked.speakers, "unplaced_speakers": linked.unplaced}
        if limits[0] and linked.speakers < limits[0]:
            counts["requested_speakers"] = limits[0]  # kept only when not met, so that the page can say it
        segments.method = {"windows": len(windows), **settings, **counts}
        return segments

    async def _window_outputs(
        self, pipeline: Any, audio_path: str, windows: List[Window], maximum: Optional[int]
    ) -> List[WindowOutput]:
        """A cancelled run starts no further window; the one already running cannot be stopped."""
        outputs = []
        for index, window in enumerate(windows):
            work = asyncio.to_thread(self._run_window, pipeline, audio_path, index, window, maximum)
            try:
                outputs.append(await work)
            except Exception as exc:
                failed = exc if isinstance(exc, SeparationError) else _separation_error(exc)
                where = f"Window {index + 1} of {len(windows)}"
                raise SeparationError(failed.reason, f"{where}: {failed}") from exc
            logger.info("Separated window %d of %d", index + 1, len(windows))
        return outputs

    def _run_window(
        self, pipeline: Any, audio_path: str, index: int, window: Window, maximum: Optional[int]
    ) -> WindowOutput:
        """One window (blocking). Only the maximum applies to it: a window may hold fewer people than the whole."""
        span = (window.first, window.frames)
        output = self._run_diarization(pipeline, audio_path, None, maximum, span)
        annotation = _annotation_of(output)
        labels = annotation.labels()
        embeddings = getattr(output, "speaker_embeddings", None)
        if labels and (embeddings is None or len(embeddings) != len(labels)):
            raise SeparationError(REASON_ERROR, "The separation gave no voice embedding for each speaker")
        exclusive = getattr(output, "exclusive_speaker_diarization", None)
        return read_window(
            index,
            window,
            _turns_of(annotation),
            None if exclusive is None else _turns_of(exclusive),
            labels,
            embeddings if labels else [],
        )

    def _run_diarization(
        self,
        pipeline: Any,
        audio_path: str,
        min_speakers: Optional[int],
        max_speakers: Optional[int],
        span: Optional[Tuple[int, int]] = None,
    ) -> Any:
        """Run diarization (blocking, called via asyncio.to_thread).

        Args:
            pipeline: Pyannote Pipeline instance
            audio_path: Path to audio file
            min_speakers: Minimum speakers
            max_speakers: Maximum speakers
            span: ``(first frame, frames)`` to separate; None for the whole file

        Returns:
            Pyannote Annotation object
        """
        kwargs = {}
        if min_speakers is not None:
            kwargs["min_speakers"] = min_speakers
        if max_speakers is not None:
            kwargs["max_speakers"] = max_speakers

        with _audio_input(audio_path, span) as audio:
            return pipeline(audio, hook=separation_memory_hook, **kwargs)


def _annotation_of(output: Any) -> Any:
    """pyannote 4.x returns an object holding the annotation; 3.x returned the annotation itself."""
    return output if hasattr(output, "itertracks") else output.speaker_diarization


def _turns_of(annotation: Any) -> List[Tuple[str, float, float]]:
    return [(speaker, turn.start, turn.end) for turn, _, speaker in annotation.itertracks(yield_label=True)]


def _segments_of(annotation: Any) -> List["SpeakerSegment"]:
    return [SpeakerSegment(*turn) for turn in _turns_of(annotation)]


def _separation_error(exc: Exception) -> SeparationError:
    """*exc* as the reason stored on the recording, logged."""
    if isinstance(exc, DiskReserveError):
        logger.error("Diarization has no disk space: %s", exc)
        return SeparationError(REASON_DISK, "Not enough free disk space to separate the speakers")
    if lacked_memory(exc):
        logger.error("Diarization ran out of memory")
        return SeparationError(REASON_MEMORY, "Diarization ran out of memory")
    logger.error("Diarization failed: %s", exc)
    return SeparationError(REASON_ERROR, f"Diarization failed: {type(exc).__name__}")


def _window_settings() -> dict:
    return {
        "window_seconds": env("AUTOBOT_TRANSCRIBER_SEPARATION_WINDOW_SECONDS"),
        "overlap_seconds": env("AUTOBOT_TRANSCRIBER_SEPARATION_OVERLAP_SECONDS"),
        "link_distance": env("AUTOBOT_TRANSCRIBER_SEPARATION_LINK_DISTANCE"),
    }


def _windows_of(audio_path: str, settings: dict) -> List[Window]:
    """The windows of a 16-bit PCM WAV; none for any other file, which the pipeline is given whole."""
    try:
        with open_wav(audio_path) as source:
            rate = source.getframerate()
            total = _frame_count(source, audio_path)
            if source.getsampwidth() != 2 or rate <= 0 or total <= 0:
                return []
    except (wave.Error, EOFError, OSError):
        return []
    return plan_windows(total, rate, settings["window_seconds"], settings["overlap_seconds"])


def _frame_count(source: "wave.Wave_read", audio_path: str) -> int:
    frame_bytes = max(1, source.getnchannels() * source.getsampwidth())
    return min(source.getnframes(), os.path.getsize(audio_path) // frame_bytes)  # a header may claim more


#: Frames read at a time while the waveform is filled.
_BLOCK_FRAMES = 65536


@contextlib.contextmanager
def _audio_input(audio_path: str, span: Optional[Tuple[int, int]] = None) -> Iterator[Any]:
    """A 16-bit PCM WAV as a waveform, so decoding does not depend on torchcodec; else the path.

    With *span*, ``(first frame, frames)``, the waveform holds that window only, and the path is never given in
    its place. The samples are memory-mapped from a file in the media work directory, so they need not stay in
    memory. The file is removed on exit.
    """
    try:
        source = open_wav(audio_path)
    except (wave.Error, EOFError, OSError):
        if span is not None:
            raise
        yield audio_path
        return
    with source:
        total = _frame_count(source, audio_path) if span is None else span[1]
        if span is None and (source.getsampwidth() != 2 or total <= 0):
            yield audio_path
            return
        if span is not None:
            source.setpos(span[0])
        with full_disk_is_a_reserve_error(), decode_work_dir() as work_dir:
            samples = _float_samples(source, os.path.join(work_dir, "waveform.f32"), total)
            # A header may overstate the file by its own length; more than a second short is missing audio.
            if span is not None and samples.shape[1] < total - source.getframerate():
                raise SeparationError(REASON_ERROR, "The audio ends before the recording does")
            yield {"waveform": lazy_torch().from_numpy(samples), "sample_rate": source.getframerate()}


def _mapped_samples(path: str, channels: int, total: int) -> "np.ndarray":
    """A writable ``(channels, total)`` float32 array backed by the file *path*, its disk space taken now."""
    size = channels * total * np.dtype(np.float32).itemsize
    require_disk_reserve(os.path.dirname(path), size)
    with open(path, "wb") as handle:
        os.posix_fallocate(handle.fileno(), 0, size)  # a full disk fails here, not at a later write to the map
    return np.asarray(np.memmap(path, dtype=np.float32, mode="r+", shape=(channels, total)))


def _float_samples(source: "wave.Wave_read", path: str, total: int) -> "np.ndarray":
    """``(channels, frames)`` float32 samples in the file *path*, filled block by block.

    The file holds what the pipeline is given, the recording or one window of it (4 bytes a sample).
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
