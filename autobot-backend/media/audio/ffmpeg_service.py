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
from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_constants import SecurityConstants
from autobot_shared.subprocess_reap import kill_and_reap

logger = get_logger(__name__)

#: Wall-clock cap on one ffmpeg extraction (#17778): a hostile or corrupt upload can
#: otherwise keep the process, and the request waiting on it, alive forever.
FFMPEG_TIMEOUT_SECONDS = env_float("AUTOBOT_FFMPEG_TIMEOUT_SECONDS", 300.0)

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
    """ffmpeg ran out of time. A ``RuntimeError`` too: callers handle every other ffmpeg failure as one."""


async def _communicate_bounded(process: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    """``communicate()`` under :data:`FFMPEG_TIMEOUT_SECONDS`; kill and reap on timeout OR cancel.

    A caller's own deadline cancels this coroutine long before the 300 s cap -- e.g. the
    ``asyncio.wait_for`` in ``VoiceProcessor.process`` around the multimodal audio decode.
    Without the ``CancelledError`` branch ffmpeg would keep running (#17778). The Whisper
    inference that follows runs in a worker thread (``asyncio.to_thread``); a thread cannot
    be cancelled, so a cancelled request leaves it running to completion while it holds
    ``_whisper_inference_lock``. That is stated, not bounded: stopping it would need
    cooperative cancellation inside the transformers pipeline call.
    """
    try:
        return await asyncio.wait_for(process.communicate(), timeout=FFMPEG_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        await kill_and_reap(process, bounded=True)
        raise FFmpegTimeoutError(f"FFmpeg extraction timed out after {FFMPEG_TIMEOUT_SECONDS:.0f}s") from None
    except asyncio.CancelledError:
        await kill_and_reap(process, bounded=True)
        raise


class FFmpegService:
    """Service for audio extraction and normalization using FFmpeg."""

    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        """Initialize FFmpeg service.

        Args:
            ffmpeg_path: Path to ffmpeg binary (default: "ffmpeg" from PATH)
        """
        self.ffmpeg_path = ffmpeg_path

    async def extract_audio(
        self,
        input_path: str,
        output_path: Optional[str] = None,
        sample_rate: int = STT_SAMPLE_RATE,
        channels: int = STT_CHANNELS,
        max_duration: Optional[float] = None,
    ) -> str:
        """Extract and normalize audio to WAV format.

        Security hardening (Issue #9214):
        - Extension whitelist validation
        - Protocol whitelist (blocks HLS/HTTP demuxers)
        - Demuxer pinning with -f flag
        - Path validation (must be absolute)

        Args:
            input_path: Path to input audio/video file
            output_path: Optional output path (creates temp file if not provided)
            sample_rate: Target sample rate in Hz (default: STT_SAMPLE_RATE)
            channels: Number of audio channels (default: 1 for mono)
            max_duration: Optional ``-t`` cap in seconds on the decoded output (bounds a
                decompression bomb); ``None`` keeps the whole stream

        Returns:
            Path to normalized WAV file

        Raises:
            RuntimeError: If FFmpeg extraction fails
            FileNotFoundError: If input file doesn't exist
            ValueError: If file extension is not allowed
        """
        # Security: Validate extension
        input_ext = Path(input_path).suffix.lower()
        if input_ext not in ALLOWED_EXTENSIONS:
            raise ValueError(f"File extension '{input_ext}' not allowed. Allowed: {', '.join(ALLOWED_EXTENSIONS)}")

        # Security: Reject relative paths
        if not os.path.isabs(input_path):
            raise ValueError(f"Only absolute paths allowed: {input_path}")

        if not os.path.exists(input_path):
            raise FileNotFoundError(f"Input file not found: {input_path}")

        # Security: Reject symlinks
        if os.path.islink(input_path):
            raise ValueError(f"Symlinks not allowed: {input_path}")

        # Create output path if not provided
        if output_path is None:
            temp_fd, output_path = tempfile.mkstemp(suffix=".wav", prefix="audio_")
            os.close(temp_fd)

        # Get format for demuxer pinning
        input_format = EXTENSION_TO_FORMAT.get(input_ext)

        # Build FFmpeg command with security hardening
        cmd = [
            self.ffmpeg_path,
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
            # above, at the application level, before ffmpeg is ever invoked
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
                "-vn",  # No video
                "-acodec",
                "pcm_s16le",  # PCM 16-bit little-endian
                "-ar",
                str(sample_rate),  # Sample rate
                "-ac",
                str(channels),  # Mono/stereo
                *(["-t", f"{max_duration:g}"] if max_duration else []),
                "-y",  # Overwrite output
                output_path,
            ]
        )

        logger.info("Extracting audio: %s → %s", input_path, output_path)
        logger.debug("FFmpeg command: %s", " ".join(cmd))

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await _communicate_bounded(process)

            if process.returncode != 0:
                error_msg = stderr.decode("utf-8", errors="replace")
                logger.error("FFmpeg extraction failed: %s", error_msg)
                raise RuntimeError(f"FFmpeg extraction failed: {error_msg}")

            logger.info("Audio extracted successfully to %s", output_path)
            return output_path

        except FileNotFoundError:
            raise RuntimeError(f"FFmpeg not found at {self.ffmpeg_path}. Please install FFmpeg: apt-get install ffmpeg")
        except Exception as exc:
            logger.error("Audio extraction error: %s", exc)
            # Clean up output file on error
            if os.path.exists(output_path):
                try:
                    os.unlink(output_path)
                except OSError:
                    pass
            raise

    async def has_video_stream(self, file_path: str) -> bool | None:
        """True when the file has a moving picture; embedded cover art does not count (#23668).

        None, never an error, when it cannot be probed: unknown, to be asked again.
        """
        if Path(file_path).suffix.lower() not in ALLOWED_EXTENSIONS or os.path.islink(file_path):
            return None
        cmd = ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries"]
        cmd += ["stream_disposition=attached_pic", "-of", "default=noprint_wrappers=1:nokey=1", file_path]
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await _communicate_bounded(process)
        except (OSError, asyncio.TimeoutError, RuntimeError) as exc:
            logger.warning("Could not probe for a video stream: %s", type(exc).__name__)
            return None
        if process.returncode != 0:
            return None
        return "0" in stdout.decode("utf-8", errors="replace").split()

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

        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            file_path,
        ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await _communicate_bounded(process)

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
