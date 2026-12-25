# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Audio / Video / YouTube Connector

Issue #3243: Ingests audio/video content into the knowledge base by:
  1. Accepting a local audio/video file path, a YouTube URL, or a direct
     audio URL.
  2. Extracting audio via yt-dlp (YouTube/remote) or direct read (local).
  3. Transcribing via the canonical pinned Whisper pipeline (media.audio.pipeline),
     after measuring the recording's energy. No NPU route and no second engine (#20604, #23678).
  4. Feeding the transcription through the standard ECL pipeline so it lands
     in ChromaDB with timestamp-anchored chunk metadata.

Supported source types
  - Local files: mp3, wav, m4a, ogg, flac, mp4, mkv, webm
  - YouTube URLs: https://www.youtube.com/watch?v=...  or  https://youtu.be/...
  - Direct audio URLs: any http/https link with an audio/video extension

Configuration keys (all under ConnectorConfig.config):
  sources (list[str]):        File paths or URLs to ingest.
  whisper_model (str):        Accepted for compatibility and validated against the known sizes; the pinned
                              pipeline's size is what transcribes, whatever is requested.
  language (str|None):        ISO-639-1 hint, e.g. "en".  None = auto-detect.
  npu_timeout (float):        Least seconds allowed for transcribing one piece of a recording (key
                              name kept for existing configs). Default 120.
"""

import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import TYPE_CHECKING, List

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import SecurityConstants
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE, whisper_size
from autobot_shared.time_utils import now_utc
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

if TYPE_CHECKING:
    from media.audio.chunked_transcription import PieceTranscript

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Supported local extensions
# ---------------------------------------------------------------------------
# Derived from the canonical upload allowlist (#13615). This was two literals,
# ``_AUDIO_EXTS`` and ``_VIDEO_EXTS``, neither of which anything gated on on
# its own -- both call sites below use the union, so the audio-only name read
# as an allowlist it never was. The union's delta from canonical (.mkv, .avi,
# .mov) and the reason for it are recorded on the constant.
_MEDIA_EXTS = SecurityConstants.ALLOWED_AUDIO_EXTENSIONS  # one set, no connector-local delta (#13615)

# YouTube URL patterns
_YT_PATTERN = re.compile(r"(https?://)?(www\.)?(youtube\.com/watch\?v=|youtu\.be/)[\w\-]+")


def _is_youtube_url(url: str) -> bool:
    return bool(_YT_PATTERN.match(url))


def _source_id_for(path_or_url: str) -> str:
    """Stable 32-char hex ID derived from the path/URL."""
    return hashlib.sha256(path_or_url.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------


class SpeechModelUnavailableError(RuntimeError):
    """The pinned pipeline could not transcribe; nothing is ingested."""


async def _transcribe_with_pipeline(audio_path: str, language: str | None, timeout: float) -> "PieceTranscript":
    """Transcribe on this node with the one pinned pipeline, piece by piece, behind an acoustic silence check.

    The pipeline returns text only (no ``no_speech_prob``), so the energy of the recording is measured first.
    A recording that cannot be measured raises ``UnmeasurableAudioError``: unchecked text is never ingested.
    *timeout* is the least time allowed for one piece, not counting the wait for the model.
    """
    # Imported here, not at module level: the registry loads this module for every connector-type listing, and the
    # media.audio and voice_processing package __init__s pull the decode and speech stacks (#17138).
    from media.audio.chunked_transcription import transcribe_in_pieces
    from media.audio.pipeline import TranscriptionEngineHung
    from media.audio.recording_energy import decode_and_measure

    with tempfile.TemporaryDirectory() as work_dir:
        wav_path, energy = await decode_and_measure(audio_path, work_dir)
        try:
            transcript = await transcribe_in_pieces(
                wav_path,
                energy,
                language=language or "",
                piece_timeout=max(timeout, float(env("AUTOBOT_KB_AUDIO_CHUNK_SECONDS"))),
                keep=lambda piece, rms: _reject_hallucinated_transcript(piece, language, rms),
            )
        except TranscriptionEngineHung as exc:  # #23121
            raise SpeechModelUnavailableError(str(exc)) from exc
    if transcript is None:
        raise SpeechModelUnavailableError("The speech recognition model could not be loaded; see the backend log")
    return transcript


def _reject_hallucinated_transcript(text: str, language: str | None, rms: float) -> str:
    """Blank a transcript Whisper hallucinated from silence (#13104).

    Ingesting a phantom sentence puts text in the knowledge base that no source
    ever contained, so the same filter applies here as on the live voice route.
    """
    from voice_processing.hallucination_filter import is_silence_hallucination

    if is_silence_hallucination(text, language, rms=rms):
        logger.info("Discarded hallucinated audio transcript before ingestion: %r", text)
        return ""
    return text


async def _download_audio_yt_dlp(url: str, dest_dir: str) -> str:
    """Download audio track from a YouTube/remote URL via yt-dlp.

    Returns the path to the downloaded audio file.
    Raises RuntimeError if yt-dlp is not installed or download fails.
    """
    try:
        import yt_dlp  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError("yt-dlp not installed.  Run: pip install yt-dlp") from exc

    output_template = os.path.join(dest_dir, "%(id)s.%(ext)s")
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": output_template,
        "quiet": True,
        "no_warnings": True,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "128",
            }
        ],
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        video_id = info.get("id", "audio")

    # yt-dlp renames the file after post-processing
    expected = os.path.join(dest_dir, f"{video_id}.mp3")
    if os.path.exists(expected):
        return expected

    # Fallback: find any audio file in the temp dir
    for fname in os.listdir(dest_dir):
        fpath = os.path.join(dest_dir, fname)
        if os.path.splitext(fname)[1] in _MEDIA_EXTS:
            return fpath

    raise RuntimeError(f"yt-dlp completed but no audio file found in {dest_dir}")


def _extract_yt_metadata(url: str) -> dict:
    """Return title, uploader, duration, thumbnail from yt-dlp without downloading."""
    try:
        import yt_dlp  # type: ignore[import-untyped]

        ydl_opts = {"quiet": True, "no_warnings": True, "skip_download": True}
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return {
                "title": info.get("title", ""),
                "uploader": info.get("uploader", ""),
                "duration_seconds": info.get("duration", 0),
                "thumbnail": info.get("thumbnail", ""),
                "webpage_url": info.get("webpage_url", url),
            }
    except Exception as exc:
        logger.warning("Could not fetch metadata for %s: %s", url, exc)
        return {"title": "", "webpage_url": url}


# ---------------------------------------------------------------------------
# Connector implementation
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("audio")
class AudioConnector(AbstractConnector):
    """Connector that transcribes audio/video files and YouTube URLs into text.

    Config keys (all under ConnectorConfig.config):
        sources (list[str]):   File paths or URLs to process.
        whisper_model (str):   Validated, but the pinned size is used.
        language (str|None):   Language hint. None = auto-detect.
        npu_timeout (float):   Least seconds allowed for one piece. Default 120.
    """

    connector_type = "audio"
    # Issue #4421: zero-config — local files or public YouTube/media URLs; no
    # credentials required.  The pinned Whisper model runs on this node.
    tier = 0

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._sources: List[str] = cfg.get("sources", [])
        self._whisper_model: str = whisper_size(cfg.get("whisper_model"))
        self._language: str | None = cfg.get("language") or None
        self._npu_timeout: float = float(cfg.get("npu_timeout", 120.0))

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify that at least one source is reachable."""
        if not self._sources:
            return False
        for src in self._sources:
            if src.startswith(("http://", "https://")):
                return True  # remote URLs are assumed reachable
            if os.path.exists(src):
                return True
        return False

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every configured source."""
        results: List[SourceInfo] = []
        for src in self._sources:
            source_id = _source_id_for(src)
            is_local = not src.startswith(("http://", "https://"))

            if is_local:
                stat = os.stat(src) if os.path.exists(src) else None
                size = stat.st_size if stat else 0
                mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc) if stat else now_utc()
            else:
                size = 0
                mtime = now_utc()

            results.append(
                SourceInfo(
                    source_id=source_id,
                    name=os.path.basename(src) if is_local else src,
                    path=src,
                    content_type="audio/x-audio",
                    size_bytes=size,
                    last_modified=mtime,
                    metadata={"original_path": src},
                )
            )
        return results

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Return all sources as 'added' (audio content is immutable once ingested)."""
        sources = await self.discover_sources()
        return [
            ChangeInfo(
                source_id=s.source_id,
                change_type="added",
                timestamp=s.last_modified,
                details={"original_path": s.metadata.get("original_path", "")},
            )
            for s in sources
        ]

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Fetch and transcribe a single source identified by *source_id*."""
        # Resolve original path from source_id
        original_path: str | None = None
        for src in self._sources:
            if _source_id_for(src) == source_id:
                original_path = src
                break

        if original_path is None:
            logger.warning("No source found for id=%s", source_id)
            return None

        return await self._transcribe_source(source_id, original_path)

    # ------------------------------------------------------------------
    # Transcription orchestration
    # ------------------------------------------------------------------

    async def _transcribe_source(self, source_id: str, source: str) -> ContentResult:
        """Resolve source to an audio file path, then transcribe."""
        is_remote = source.startswith(("http://", "https://"))

        with tempfile.TemporaryDirectory() as tmp_dir:
            if is_remote:
                audio_path, extra_meta = await self._resolve_remote(source, tmp_dir)
            else:
                _validate_local_path(source)
                audio_path = source
                extra_meta = {}

            transcript = await self._run_transcription(audio_path)

        metadata = _build_metadata(source, extra_meta)
        if transcript.no_speech:
            metadata["no_speech"] = transcript.no_speech_text()
        return ContentResult(
            source_id=source_id,
            content=transcript.text,
            content_type="text/plain",
            metadata=metadata,
        )

    async def _resolve_remote(self, url: str, tmp_dir: str) -> "tuple[str, dict]":
        """Download remote URL to tmp_dir.  Returns (audio_path, extra_metadata)."""
        if _is_youtube_url(url):
            extra_meta = _extract_yt_metadata(url)
            audio_path = await _download_audio_yt_dlp(url, tmp_dir)
        else:
            audio_path = await _download_direct_url(url, tmp_dir)
            extra_meta = {}
        return audio_path, extra_meta

    async def _run_transcription(self, audio_path: str) -> "PieceTranscript":
        """Transcribe with the pinned pipeline; empty text means the silence check found no speech.

        ``whisper_model`` is still accepted (validated at construction) but selects no other engine: every
        recording is transcribed with the pinned size.
        """
        if self._whisper_model != SPEECH_TO_TEXT_SIZE:
            logger.warning(
                "whisper_model=%s was requested; transcribing with the pinned %s model",
                self._whisper_model,
                SPEECH_TO_TEXT_SIZE,
            )
        return await _transcribe_with_pipeline(audio_path, self._language, self._npu_timeout)


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


async def _download_direct_url(url: str, dest_dir: str) -> str:
    """Download a direct audio URL to dest_dir and return the local path."""
    import aiohttp

    from autobot_shared.http_client import get_http_client
    from knowledge.connectors.base import CONTENT_URL_EGRESS

    filename = os.path.basename(url.split("?")[0]) or "audio.mp3"
    dest_path = os.path.join(dest_dir, filename)

    # *url* is an arbitrary download target, not operator config — public-only,
    # so the instance-host opt-in can never extend to it (#13625, Rule 8).
    async with get_http_client().tracked_request(
        "GET", url, timeout=aiohttp.ClientTimeout(total=300), guard_egress=CONTENT_URL_EGRESS
    ) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Failed to download {url}: HTTP {resp.status}")
        with open(dest_path, "wb", encoding=None) as fh:  # type: ignore[call-overload]
            async for chunk in resp.content.iter_chunked(65536):
                fh.write(chunk)
    return dest_path


def _validate_local_path(path: str) -> None:
    """Raise ValueError if path is not a safe absolute path to an existing media file."""
    if not os.path.isabs(path):
        raise ValueError(f"Local audio path must be absolute: {path!r}")
    if not os.path.exists(path):
        raise ValueError(f"Audio file not found: {path!r}")
    ext = os.path.splitext(path.lower())[1]
    if ext not in _MEDIA_EXTS:
        raise ValueError(f"Unsupported audio/video extension {ext!r}. Allowed: {sorted(_MEDIA_EXTS)}")


def _build_metadata(source: str, extra: dict) -> dict:
    """Build a metadata dict for the transcribed content."""
    return {
        "source": source,
        "source_url": source,
        "content_type": "audio_transcript",
        "title": extra.get("title", os.path.basename(source)),
        "uploader": extra.get("uploader", ""),
        "duration_seconds": extra.get("duration_seconds", 0),
        "thumbnail": extra.get("thumbnail", ""),
        "category": "audio",
        "type": "audio_transcript",
    }
