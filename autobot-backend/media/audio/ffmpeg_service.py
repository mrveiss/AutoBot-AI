# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# FFmpeg Audio Processing Service
# Issue #9044: Audio extraction and normalization for transcription pipeline
# Issue #9214: Security hardening against path injection

"""FFmpeg service for audio extraction and normalization to WAV format."""

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Optional

from autobot_shared.audio_params import STT_CHANNELS, STT_SAMPLE_RATE
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_constants import SecurityConstants
from autobot_shared.subprocess_reap import kill_and_reap
from media.audio.container import identify_file
from media.audio.disk_reserve import require_disk_reserve
from media.audio.ffmpeg_limits import limit_failure, limited_process

logger = get_logger(__name__)

#: Longest ffmpeg may go without its output file changing before it is killed (#17778): a hung or hostile file
#: cannot hold a worker forever, and a long one takes as long as it needs (#23731). ffprobe writes no file, so for
#: it this is the longest one probe of the headers may take.
FFMPEG_STALL_SECONDS = env_float_clamped("AUTOBOT_FFMPEG_TIMEOUT_SECONDS", 300.0, positive_finite=True)
_POLL_SECONDS = 1.0

# Allowed audio extensions. The "must match upload_security.py" comment this
# replaces was an invariant nothing enforced — it is now the same object (#13512).
ALLOWED_EXTENSIONS = SecurityConstants.ALLOWED_AUDIO_EXTENSIONS

# Extension to FFmpeg format mapping (for -f flag)
EXTENSION_TO_FORMAT = {
    ".wav": "wav",
    ".mp3": "mp3",
    ".mp4": "mp4",
    ".m4a": "m4a",
    ".ogg": "ogg",
    ".flac": "flac",
    ".webm": "webm",
    # #13615: the allowlist collapsed to one set, so these three are now
    # admitted everywhere and need a pinned demuxer like the rest -- an
    # unmapped extension leaves `input_format` None and lets ffmpeg probe,
    # which is the format-confusion the pinning exists to prevent.
    #
    # Names verified against `ffmpeg -h demuxer=<name>`, not guessed:
    #   matroska -> "matroska,webm"              (shared with .webm)
    #   avi      -> "avi"
    #   mov      -> "mov,mp4,m4a,3gp,3g2,mj2"    (shared with .mp4/.m4a)
    ".mkv": "matroska",
    ".avi": "avi",
    ".mov": "mov",
}


class FFmpegTimeoutError(RuntimeError, TimeoutError):
    """ffmpeg stopped making progress. A ``RuntimeError`` too: callers handle every other ffmpeg failure as one."""


def _size_of(path: str) -> int:
    try:
        return os.path.getsize(path)
    except FileNotFoundError:  # not created yet
        return 0


def _remove_output(path: str) -> None:
    """Remove a decoded file nobody will read; one that is already gone is fine."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove %s: %s", path, exc)


def _reported_seconds(report: str) -> float | None:
    """The last output time in an ffmpeg ``-progress`` report; None when it holds none."""
    seconds = None
    with open(report, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and value.isdigit():
                seconds = int(value) / 1_000_000
    return seconds or None


async def _watch_progress(work: asyncio.Future, output_path: str | None) -> None:
    """Return when *work* ends; raise when the output stops changing or the disk reserve is reached."""
    loop = asyncio.get_running_loop()
    size, moved_at = _size_of(output_path) if output_path else 0, loop.time()
    while True:
        done, _ = await asyncio.wait({work}, timeout=min(_POLL_SECONDS, FFMPEG_STALL_SECONDS / 4))
        if done:
            return
        if output_path:
            require_disk_reserve(os.path.dirname(output_path) or ".")
            latest = _size_of(output_path)
            if latest != size:
                size, moved_at = latest, loop.time()
        if loop.time() - moved_at >= FFMPEG_STALL_SECONDS:
            raise FFmpegTimeoutError(f"FFmpeg made no progress for {FFMPEG_STALL_SECONDS:.0f}s")


async def _communicate_bounded(
    process: asyncio.subprocess.Process, output_path: str | None = None
) -> tuple[bytes, bytes]:
    """``communicate()`` while *output_path* grows; kill and reap on a stall, a full disk OR a cancel.

    A caller's own deadline cancels this coroutine -- e.g. the ``asyncio.wait_for`` in
    ``VoiceProcessor.process`` -- and ffmpeg must not keep running then (#17778). The Whisper
    inference that follows runs in a worker thread (``asyncio.to_thread``); a thread cannot
    be cancelled, so a cancelled request leaves it running to completion while it holds
    ``_whisper_inference_lock``. That is stated, not bounded: stopping it would need
    cooperative cancellation inside the transformers pipeline call.
    """
    work = asyncio.ensure_future(process.communicate())
    try:
        await _watch_progress(work, output_path)
        return work.result()
    except BaseException:
        await kill_and_reap(process, bounded=True)
        work.cancel()
        raise


def demuxer_for(path: str) -> str | None:
    """The ``-f`` value for *path*, from its content (#17993).

    A recording stored before the content was checked may match no signature; its extension then decides, as before.
    """
    own = Path(path).suffix.lower()
    try:
        found = identify_file(path, path)
    except OSError:
        found = None  # nothing is refused here: ffmpeg reports the read error itself
    return EXTENSION_TO_FORMAT.get(found or own)


def _install_hint(program: str) -> str:
    return f"FFmpeg not found at {program}. Please install FFmpeg: apt-get install ffmpeg"


def _require_program(returncode: int | None, program: str) -> None:
    """Raise when *program* was ended at a limit or is not installed; any other ending is the caller's to read."""
    if failure := limit_failure(returncode):
        raise failure
    if returncode == 127:  # the wrapper in front of it could not run it
        raise RuntimeError(_install_hint(program))


def _probe_command(file_path: str, *arguments: str) -> list[str]:
    """An ffprobe that opens only the file, with the demuxer pinned."""
    pinned = demuxer_for(file_path)
    command = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", *(["-f", pinned] if pinned else [])]
    return [*command, *arguments, "-of", "default=noprint_wrappers=1:nokey=1", file_path]


def _require_extractable(input_path: str) -> None:
    """An absolute path to a real file with an allowed extension; else ``ValueError`` or ``FileNotFoundError``."""
    input_ext = Path(input_path).suffix.lower()
    if input_ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"File extension '{input_ext}' not allowed. Allowed: {', '.join(ALLOWED_EXTENSIONS)}")
    if not os.path.isabs(input_path):
        raise ValueError(f"Only absolute paths allowed: {input_path}")
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if os.path.islink(input_path):
        raise ValueError(f"Symlinks not allowed: {input_path}")


class FFmpegService:
    """Service for audio extraction and normalization using FFmpeg."""

    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        """Initialize FFmpeg service.

        Args:
            ffmpeg_path: Path to ffmpeg binary (default: "ffmpeg" from PATH)
        """
        self.ffmpeg_path = ffmpeg_path

    def _extract_command(
        self, input_path: str, output_path: str, sample_rate: int, channels: int, max_duration: float | None
    ) -> list[str]:
        """The hardened ffmpeg command that decodes *input_path* to PCM WAV (#9214)."""
        input_format = demuxer_for(input_path)

        # Build FFmpeg command with security hardening
        cmd = [
            self.ffmpeg_path,
            # stderr is kept in memory until ffmpeg ends, so it holds errors only: hours of statistics add up.
            "-nostats",
            "-loglevel",
            "error",
            # Security: Protocol whitelist (blocks HLS/HTTP/etc.)
            "-protocol_whitelist",
            "file",
            # #14550: `-allowed_extensions` is NOT a generic/global ffmpeg option —
            # it is a private AVOption of the dash and hls DEMUXERS only (`ffmpeg -h
            # protocol=file` lists no such option; `ffmpeg -h full | grep
            # allowed_extensions` shows it scoped to "dash"/"hls"). Passing it here,
            # ahead of `-i` with no demuxer context that defines it, made ffmpeg
            # reject the whole command with "Option allowed_extensions not found" —
            # extract_audio() has been completely non-functional for every real
            # audio file, on every ffmpeg version, the entire time. This was
            # invisible because the one test that ever invoked real ffmpeg
            # (test_real_audio_extraction) was itself silently skipping in CI for
            # want of the ffmpeg binary (#14550) — a skip masking a failure masking
            # another failure. The actual extension enforcement already happens
            # in extract_audio, at the application level, before ffmpeg is ever invoked
            # (`if input_ext not in ALLOWED_EXTENSIONS: raise ValueError(...)`,
            # Issue #9214) — that check is sufficient on its own; this flag was
            # attempted defense-in-depth that ffmpeg has no mechanism to honour for
            # a plain file input.
        ]

        # Security: Pin demuxer with -f flag if known
        if input_format:
            cmd.extend(["-f", input_format])

        cmd.extend(
            [
                "-i",
                input_path,
                "-map",  # the first audio stream and nothing else (#13615)
                "0:a:0",
                "-vn",  # No video
                "-acodec",
                "pcm_s16le",  # PCM 16-bit little-endian
                "-ar",
                str(sample_rate),  # Sample rate
                "-ac",
                str(channels),  # Mono/stereo
                *(["-t", f"{max_duration:g}"] if max_duration else []),
                "-rf64",  # plain WAV up to 4 GB, RF64 above: no length limit (#23731)
                "auto",
                "-y",  # Overwrite output
                output_path,
            ]
        )
        return cmd

    async def extract_audio(
        self,
        input_path: str,
        output_path: Optional[str] = None,
        sample_rate: int = STT_SAMPLE_RATE,
        channels: int = STT_CHANNELS,
        max_duration: Optional[float] = None,
    ) -> str:
        """Extract and normalize audio to WAV format, in a limited process (#9214, #13615).

        Args:
            input_path: Path to input audio/video file
            output_path: Optional output path (creates temp file if not provided)
            sample_rate: Target sample rate in Hz (default: STT_SAMPLE_RATE)
            channels: Number of audio channels (default: 1 for mono)
            max_duration: ``-t`` cap in seconds on the decoded output, for short clips; ``None`` keeps it all

        Returns:
            Path to normalized WAV file

        Raises:
            RuntimeError: If FFmpeg extraction fails
            FileNotFoundError: If input file doesn't exist
            ValueError: If file extension is not allowed
            DiskReserveError: If decoding would use up the reserved disk space
        """
        _require_extractable(input_path)
        own_output = output_path is None
        if own_output:
            temp_fd, output_path = tempfile.mkstemp(suffix=".wav", prefix="audio_")
            os.close(temp_fd)

        output_path = os.path.abspath(output_path)  # ffmpeg runs in a directory of its own
        try:
            cmd = await asyncio.to_thread(
                self._extract_command, input_path, output_path, sample_rate, channels, max_duration
            )
        except BaseException:
            if own_output:  # a file the caller named is not touched before ffmpeg starts
                _remove_output(output_path)
            raise
        logger.info("Extracting audio: %s → %s", input_path, output_path)
        logger.debug("FFmpeg command: %s", " ".join(cmd))

        try:
            require_disk_reserve(os.path.dirname(output_path) or ".")
            pipe = asyncio.subprocess.PIPE
            async with limited_process(cmd, input_path, stdout=pipe, stderr=pipe) as process:
                _stdout, stderr = await _communicate_bounded(process, output_path)

            if failure := limit_failure(process.returncode):
                raise failure
            if process.returncode == 127:  # the wrapper in front of ffmpeg could not run it
                raise FileNotFoundError(self.ffmpeg_path)
            if process.returncode != 0:
                error_msg = stderr.decode("utf-8", errors="replace")
                logger.error("FFmpeg extraction failed: %s", error_msg)
                raise RuntimeError(f"FFmpeg extraction failed: {error_msg}")
            logger.info("Audio extracted successfully to %s", output_path)
            return output_path

        except asyncio.CancelledError:
            _remove_output(output_path)  # what is decoded so far can be gigabytes
            raise
        except FileNotFoundError:
            _remove_output(output_path)
            raise RuntimeError(_install_hint(self.ffmpeg_path))
        except Exception as exc:
            logger.error("Audio extraction error: %s", exc)
            _remove_output(output_path)
            raise

    async def has_video_stream(self, file_path: str) -> bool | None:
        """True when the file has a moving picture; embedded cover art does not count (#23668).

        None, never an error, when it cannot be probed: unknown, to be asked again.
        """
        if Path(file_path).suffix.lower() not in ALLOWED_EXTENSIONS or os.path.islink(file_path):
            return None
        file_path = os.path.abspath(file_path)
        cmd = await asyncio.to_thread(
            _probe_command, file_path, "-select_streams", "v", "-show_entries", "stream_disposition=attached_pic"
        )
        try:
            pipe = asyncio.subprocess.PIPE
            async with limited_process(cmd, file_path, stdout=pipe, stderr=pipe) as process:
                stdout, _ = await _communicate_bounded(process)
        except (OSError, asyncio.TimeoutError, RuntimeError) as exc:
            logger.warning("Could not probe for a video stream: %s", type(exc).__name__)
            return None
        if process.returncode == 127:
            logger.warning(_install_hint("ffprobe"))
        if process.returncode != 0:
            return None
        return "0" in stdout.decode("utf-8", errors="replace").split()

    async def header_duration(self, file_path: str) -> float | None:
        """Seconds the container's header states, without decoding; None when it states none.

        Raises ``RuntimeError`` when FFprobe cannot read the file.
        """
        file_path = os.path.abspath(file_path)
        cmd = await asyncio.to_thread(_probe_command, file_path, "-show_entries", "format=duration")
        try:
            pipe = asyncio.subprocess.PIPE
            async with limited_process(cmd, file_path, stdout=pipe, stderr=pipe) as process:
                stdout, _stderr = await _communicate_bounded(process)
        except OSError as exc:
            raise RuntimeError(f"FFprobe could not run: {exc}") from exc
        _require_program(process.returncode, "ffprobe")
        if process.returncode != 0:
            raise RuntimeError("FFprobe could not read the file")
        try:
            return float(stdout.decode("utf-8").strip())
        except ValueError:
            return None

    async def packet_duration(self, file_path: str) -> float | None:
        """Seconds the audio packets span, read without decoding; None when they give no time.

        A stream copy to the null muxer. It reports into a file beside the input, which the stall watch follows.
        Raises ``RuntimeError`` when FFmpeg cannot read the file.
        """
        file_path = os.path.abspath(file_path)
        report = f"{file_path}.progress"
        cmd = [self.ffmpeg_path, "-nostdin", "-nostats", "-loglevel", "error", "-protocol_whitelist", "file"]
        if input_format := await asyncio.to_thread(demuxer_for, file_path):
            cmd += ["-f", input_format]
        cmd += ["-i", file_path, "-map", "0:a:0", "-c:a", "copy", "-progress", report, "-f", "null", "-"]
        try:
            quiet, pipe = asyncio.subprocess.DEVNULL, asyncio.subprocess.PIPE
            async with limited_process(cmd, file_path, stdout=quiet, stderr=pipe) as process:
                await _communicate_bounded(process, report)
        except OSError as exc:
            raise RuntimeError(f"FFmpeg could not run: {exc}") from exc
        _require_program(process.returncode, self.ffmpeg_path)
        if process.returncode != 0:
            raise RuntimeError("FFmpeg could not read the file")
        return await asyncio.to_thread(_reported_seconds, report)

    async def get_audio_duration(self, file_path: str) -> float:
        """Get audio duration in seconds using FFprobe.

        Security: Validates extension and rejects symlinks.

        Args:
            file_path: Path to audio file

        Returns:
            Duration in seconds

        Raises:
            RuntimeError: If FFprobe fails
            ValueError: If file extension is not allowed or path is symlink
        """
        # Security: Validate extension
        file_ext = Path(file_path).suffix.lower()
        if file_ext not in ALLOWED_EXTENSIONS:
            raise ValueError(f"File extension '{file_ext}' not allowed")

        # Security: Reject symlinks
        if os.path.islink(file_path):
            raise ValueError(f"Symlinks not allowed: {file_path}")

        file_path = os.path.abspath(file_path)
        cmd = await asyncio.to_thread(_probe_command, file_path, "-show_entries", "format=duration")

        try:
            pipe = asyncio.subprocess.PIPE
            async with limited_process(cmd, file_path, stdout=pipe, stderr=pipe) as process:
                stdout, stderr = await _communicate_bounded(process)

            _require_program(process.returncode, "ffprobe")
            if process.returncode != 0:
                error_msg = stderr.decode("utf-8", errors="replace")
                raise RuntimeError(f"FFprobe failed: {error_msg}")

            duration_str = stdout.decode("utf-8").strip()
            return float(duration_str)

        except (ValueError, FileNotFoundError) as exc:
            logger.error("Failed to get audio duration: %s", exc)
            raise RuntimeError(f"Failed to get audio duration: {exc}")


# Issue #10916: lazy_singleton provides double-checked locking so concurrent
# callers cannot each create a separate FFmpegService instance.
_get_ffmpeg_service_singleton = lazy_singleton(FFmpegService)


def get_ffmpeg_service() -> FFmpegService:
    """Get or create FFmpeg service singleton (thread-safe).

    Returns:
        FFmpegService instance
    """
    return _get_ffmpeg_service_singleton()
