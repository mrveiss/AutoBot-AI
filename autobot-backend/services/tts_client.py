# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
TTS Worker Client Service (#1054)

Provides an async client for the Pocket TTS worker.
Returns raw WAV bytes for the caller to stream or play.

Usage:
    from services.tts_client import get_tts_client

    client = get_tts_client()
    if await client.is_available():
        wav_bytes = await client.synthesize("Hello world", voice_id="alba")
"""

import io
import json
import time
import wave
from collections.abc import AsyncIterator
from contextlib import aclosing

import aiohttp

from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_utils import blank_to_none
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.tts import REALTIME_FACTOR_FLOOR, TtsRoute
from autobot_shared.ssot_config import config, get_config
from autobot_shared.ssot_constants import TTL_5_MINUTES
from services.tts_rate import require_rate_applied, speech_form
from services.tts_stream_framing import STREAM_END_MARKER_HEADER, read_stream_frames

logger = get_logger(__name__)

_ssot = get_config()
TTS_WORKER_HOST = config.tts_worker_host
TTS_WORKER_PORT = config.tts_worker_port
TTS_WORKER_URL = f"http://{TTS_WORKER_HOST}:{TTS_WORKER_PORT}"

HEALTH_TIMEOUT = 2.0
SYNTHESIS_TIMEOUT = 60.0

# #12886: a worker deployed before /tts/synthesize/stream existed 404s that
# route while serving /tts/synthesize normally. The backend caches that
# negative result for this long so it costs one failed round trip per window
# instead of one per utterance, and re-probes afterwards so a worker updated
# in place resumes streaming without a backend restart.
_STREAM_PROBE_TTL_DEFAULT = TTL_5_MINUTES


def _resolve_stream_probe_ttl() -> int:
    """Return seconds to cache a negative /tts/synthesize/stream probe."""
    raw = blank_to_none(config.misc.tts_stream_probe_ttl)
    if raw is None:
        return _STREAM_PROBE_TTL_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_TTS_STREAM_PROBE_TTL=%r is not an integer; falling back to %ds",
            raw,
            _STREAM_PROBE_TTL_DEFAULT,
        )
        return _STREAM_PROBE_TTL_DEFAULT
    if value <= 0:
        logger.warning(
            "AUTOBOT_TTS_STREAM_PROBE_TTL=%d must be positive; falling back to %ds",
            value,
            _STREAM_PROBE_TTL_DEFAULT,
        )
        return _STREAM_PROBE_TTL_DEFAULT
    return value


STREAM_PROBE_TTL = _resolve_stream_probe_ttl()

_client_instance: "TTSClient | None" = None


def _wav_duration_seconds(wav_bytes: bytes) -> float:
    """Return the playable length of a WAV payload, or 0.0 if it cannot be read.

    Used to measure synthesis throughput (#12460). The worker's streamed chunks
    are complete mini-WAVs, so each one carries the header this needs. Anything
    unparseable contributes nothing rather than raising: telemetry must never be
    able to break audio delivery.
    """
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            # Arithmetic shared with generic_provider.py (#13841). This function keeps
            # the bytes input and the never-raise policy; only the formula is shared.
            return wav_duration_seconds(wav)
    except Exception:
        logger.debug("Unparseable WAV payload; excluded from throughput", exc_info=True)
        return 0.0


class _SynthesisThroughput:
    """Audio produced vs the time the worker spent producing it (#12460).

    Time-to-first-audio was fixed in #13215, but a worker that then sustains
    below real time starves the player and stutters anyway. The real-time factor
    is the number that separates those two failures, and nothing was recording
    it, so a worker running at 0.2x looked healthy on every dashboard.

    Only the intervals the worker is actually generating in are counted. This
    is an async generator feeding a WebSocket and a StreamingResponse, so it is
    suspended at each ``yield`` for as long as the consumer takes to forward the
    chunk. Billing that back-pressure to the worker would fire the
    below-real-time alert against a healthy one whenever a client is slow.

    NOT THE SAME NUMBER AS THE CLIENT'S (#13841). ``useVoiceOutput.ts``'s
    ``_observeChunkRate`` also calls its result a real-time factor, and measures
    something else on purpose: audio over WALL time since its first chunk, so it
    includes network transit and consumer scheduling. This one answers *is the
    worker fast enough*; that one answers *will the player starve*.

    So this figure MUST NOT be emitted on the stream for the client to size its
    pre-roll from. Excluding yield time is exactly what makes it wrong for that
    use: a healthy worker behind a slow link reports well above 1.0 while audio
    arrives below it, the client would skip the pre-roll, and the player would
    stutter -- the case pre-roll exists for. The two are not duplicates and
    reconciling them would break the consumer that needs the link counted.
    """

    def __init__(self, route: TtsRoute) -> None:
        self.route = route
        self._producing_seconds = 0.0
        self._audio_seconds = 0.0
        self._first_chunk_seconds: float | None = None
        self._first_chunk_audio = 0.0
        self._chunks = 0
        self._mark: float | None = None

    def start(self) -> None:
        """Open a production interval — before a request, and after each yield."""
        self._mark = time.monotonic()

    def observe(self, wav_bytes: bytes) -> None:
        """Close the production interval this payload arrived on."""
        if self._mark is not None:
            self._producing_seconds += time.monotonic() - self._mark
            self._mark = None
        duration = _wav_duration_seconds(wav_bytes)
        self._chunks += 1
        if self._first_chunk_seconds is None:
            # The first interval is connect + upload + model warm-up, not
            # generation rate. It is time-to-first-audio, and it is reported as
            # exactly that below rather than folded into the factor.
            self._first_chunk_seconds = self._producing_seconds
            self._first_chunk_audio = duration
        self._audio_seconds += duration

    def _steady_state(self) -> tuple[float, float]:
        """``(audio_seconds, wall_seconds)`` with the warm-up interval removed.

        Dropping the first interval and the audio it produced removes
        time-to-first-audio -- connect, upload and model warm-up -- which is not a
        generation rate. It does NOT make this the client's quantity, and the
        earlier version of this docstring claimed it did (review on #17887).

        What stays excluded here and is included there: ``throughput.start()``
        restarts AFTER each yield, so network transit and consumer scheduling are
        not billed to the worker. The client's ``_observeChunkRate`` measures audio
        over wall time at the far end of the link, because that is what its pre-roll
        has to survive. Warm-up removal makes the two comparable in SHAPE; it does
        not make them the same measurement, and #13841 exists because a sentence
        like the one this replaces is how they get reconciled by mistake.

        A single-chunk synthesis (the whole-utterance route) has no steady state to
        isolate, so its one interval is the only rate available.
        """
        if self._chunks > 1 and self._first_chunk_seconds is not None:
            return (
                self._audio_seconds - self._first_chunk_audio,
                self._producing_seconds - self._first_chunk_seconds,
            )
        return self._audio_seconds, self._producing_seconds

    def _emit_metrics(self, audio_seconds: float, wall_seconds: float) -> None:
        """Record the throughput, or carry on silently if metrics are unavailable."""
        try:
            # Lazy import to avoid a circular dependency with prometheus_metrics.
            from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

            metrics = get_metrics_manager()
            metrics.record_tts_synthesis(self.route, audio_seconds, wall_seconds)
        except Exception:
            logger.debug("TTS throughput metrics unavailable", exc_info=True)

    def _warn_if_below_realtime(self, audio_seconds: float, wall_seconds: float) -> None:
        """The alertable half: a sustained sub-1.0x worker stutters every player."""
        factor = audio_seconds / wall_seconds
        if factor < REALTIME_FACTOR_FLOOR:
            logger.warning(
                "TTS synthesis ran below real time: %.2fx (%.1fs of audio in %.1fs via %s) — "
                "streamed playback drains faster than the worker fills it",
                factor,
                audio_seconds,
                wall_seconds,
                self.route,
            )

    def report(self) -> None:
        """Emit the metrics and warn when the worker ran below real time.

        A synthesis that produced no measurable audio (cancelled before the
        first chunk, or an unparseable payload) carries no rate and is skipped
        rather than recorded as a 0.0x outlier.
        """
        audio_seconds, wall_seconds = self._steady_state()
        # Latency telemetry stands on its own — a payload we could not measure
        # the duration of still tells us how long the caller waited. So this runs
        # before the no-measurable-audio return below, not after it.
        if self._first_chunk_seconds is not None:
            self._record_first_chunk(self._first_chunk_seconds)
        if audio_seconds <= 0 or wall_seconds <= 0:
            return
        self._emit_metrics(audio_seconds, wall_seconds)
        self._warn_if_below_realtime(audio_seconds, wall_seconds)

    def _record_first_chunk(self, seconds: float) -> None:
        """Report time-to-first-audio, independent of whether a rate was derived."""
        try:
            from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

            get_metrics_manager().record_tts_first_chunk(self.route, seconds)
        except Exception:
            logger.debug("TTS first-chunk metrics unavailable", exc_info=True)


#: First HTTP status that means the worker, not the request, failed.
HTTP_SERVER_ERROR_MIN = 500


class TTSReferenceAudioRejected(RuntimeError):
    """The worker could not decode the reference audio (HTTP 422): the client's file, not a server fault (#18477)."""


#: The code the worker and this API give a delete refused because a synthesis holds the voice (#23315).
VOICE_IN_USE_CODE = "voice.in_use"


class TTSVoiceInUse(RuntimeError):
    """The worker refused to delete a voice a running synthesis holds (HTTP 409); retry once it ends (#23315)."""


#: What the worker's 404 detail holds for a voice it does not have; any other 404 is a route it does not serve.
UNKNOWN_VOICE_DETAIL = "Voice profile not found"


class TTSVoiceNotFound(RuntimeError):
    """The worker holds no voice with the requested id (HTTP 404): the request's fault, not the worker's (#19866)."""


def _raise_for_unknown_voice(status: int, body: str) -> None:
    """Raise ``TTSVoiceNotFound`` when the worker's answer says it does not have the voice."""
    if status == 404 and UNKNOWN_VOICE_DETAIL in body:
        raise TTSVoiceNotFound(f"TTS worker error {status}: {body}")


class TTSWorkerUnavailable(RuntimeError):
    """The worker answered with a server error (HTTP 5xx): the worker is at fault, not the request (#17783).

    The only worker failure a caller may answer with a different voice; every other ``RuntimeError`` is the
    caller's request being refused and must surface.
    """


#: An answer that says the route is not served. An unknown voice is a 404 too, and is told apart before this.
_ROUTE_NOT_SERVED = (404, 405)


def raise_for_worker_status(status: int, body: str, what: str = "TTS worker error") -> None:
    """Raise ``TTSWorkerUnavailable`` for a 5xx or a route nothing serves, else a plain ``RuntimeError`` (#19866)."""
    down = status >= HTTP_SERVER_ERROR_MIN or status in _ROUTE_NOT_SERVED
    error = TTSWorkerUnavailable if down else RuntimeError
    raise error(f"{what} {status}: {body}")


def _is_unsupported_audio(body: str) -> bool:
    """Whether a worker 422 is the undecodable-reference rejection (#18477).

    A 422 carrying ``UNSUPPORTED_AUDIO_CODE`` is. So is a 422 carrying no code at all: a worker still on the
    pre-code template sends a plain-text detail, and a mixed deploy must keep its typed rejection rather than
    turn it into a 500. A 422 with a different code is some other refusal, and so is FastAPI's request-validation
    422 (a ``detail`` list): that is a malformed request, which no worker template sends for audio.
    """
    # Function-local: the media package import chain is not inert (see api/voice.py _whisper_sync).
    from media.audio.reference_wav import UNSUPPORTED_AUDIO_CODE  # noqa: PLC0415

    try:
        detail = json.loads(body).get("detail")
    except (ValueError, AttributeError):
        return True  # not a JSON object: no code
    if isinstance(detail, list):
        return False  # FastAPI request validation: a bad request, not the reference audio
    code = detail.get("code") if isinstance(detail, dict) else None
    return code is None or code == UNSUPPORTED_AUDIO_CODE


async def _error_body(resp: aiohttp.ClientResponse) -> str:
    """Read a worker error body without losing the status classification.

    A truncated or undecodable error body (``aiohttp.ClientPayloadError``, ``UnicodeDecodeError``) must not
    replace the status-based verdict: a 5xx stays ``TTSWorkerUnavailable`` and a 4xx stays a refused request,
    instead of surfacing as a transport failure that the caller answers with the offline voice (#17783).
    """
    try:
        return await resp.text()
    except (aiohttp.ClientError, UnicodeDecodeError) as exc:
        return f"<error body unreadable: {type(exc).__name__}>"


class TTSStreamUnsupported(RuntimeError):
    """The worker does not serve ``/tts/synthesize/stream`` (#12886).

    Distinct from a generic worker failure: it means the deployed worker's
    route table predates the backend calling it, so the whole-utterance route
    is the correct thing to use instead. Any other status is a real error and
    must not be retried against a different endpoint.
    """


class TTSClient:
    """Async HTTP client for the AutoBot TTS worker."""

    def __init__(self, base_url: str = TTS_WORKER_URL) -> None:
        self.base_url = base_url
        # monotonic deadline until which the streaming route is known-absent
        self._stream_absent_until: float = 0.0

    async def is_available(self) -> bool:
        """Return True if the TTS worker health check passes."""
        try:
            timeout = aiohttp.ClientTimeout(total=HEALTH_TIMEOUT)
            client = get_http_client()
            async with client.tracked_request(
                "GET", f"{self.base_url}/health", timeout=timeout, suppress_error_log=True, guard_egress=EGRESS_POLICY
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("model_loaded", False)
        except Exception as e:
            logger.debug("TTS worker health check failed: %s", e)
        return False

    async def synthesize(self, text: str, voice_id: str = "", language: str = "", rate: float | None = None) -> bytes:
        """Send text to TTS worker and return WAV bytes; ``rate`` is a factor of the voice's own speed (#23136)."""
        timeout = aiohttp.ClientTimeout(total=SYNTHESIS_TIMEOUT)
        data = speech_form(text, voice_id, language, rate)
        client = get_http_client()
        async with client.tracked_request(
            "POST", f"{self.base_url}/tts/synthesize", data=data, timeout=timeout, guard_egress=EGRESS_POLICY
        ) as resp:
            if resp.status != 200:
                body = await _error_body(resp)
                _raise_for_unknown_voice(resp.status, body)
                raise_for_worker_status(resp.status, body)
            require_rate_applied(resp.headers, rate)
            return await resp.read()

    async def synthesize_stream(
        self, text: str, voice_id: str = "", language: str = "", rate: float | None = None
    ) -> AsyncIterator[bytes]:
        """Stream TTS audio from the worker as individually-decodable WAV chunks (#12501).

        Consumes the worker's length-prefixed framing
        (``[4-byte big-endian length][WAV bytes]``, then its terminal frame, see
        ``/tts/synthesize/stream`` in tts-worker.py.j2 and ``read_stream_frames``) and yields each
        chunk's raw WAV bytes as soon as it arrives, so the caller can
        forward audio to the client the instant the first ~250ms is ready
        instead of waiting for the whole utterance.
        """
        timeout = aiohttp.ClientTimeout(total=SYNTHESIS_TIMEOUT)
        data = speech_form(text, voice_id, language, rate)
        client = get_http_client()
        async with client.tracked_request(
            "POST",
            f"{self.base_url}/tts/synthesize/stream",
            data=data,
            timeout=timeout,
            headers={STREAM_END_MARKER_HEADER: "1"},  # ask for terminal frames; an older worker ignores it (#23372)
            guard_egress=EGRESS_POLICY,
        ) as resp:
            if resp.status in _ROUTE_NOT_SERVED:
                # An unknown voice is a 404 too, and says nothing about the route (#19866).
                _raise_for_unknown_voice(resp.status, await _error_body(resp))
                # Route table skew, not a synthesis failure — see #12886.
                raise TTSStreamUnsupported(f"TTS worker error {resp.status}: worker does not serve the stream route")
            if resp.status != 200:
                raise_for_worker_status(resp.status, await _error_body(resp))
            require_rate_applied(resp.headers, rate)  # before any chunk: an old worker would speak at its own speed
            marked = resp.headers.get(STREAM_END_MARKER_HEADER) == "1"
            async with aclosing(read_stream_frames(resp.content, marked)) as frames:
                async for chunk in frames:
                    yield chunk

    def _streaming_known_absent(self) -> bool:
        """True while a recent probe showed the worker lacks the stream route."""
        return time.monotonic() < self._stream_absent_until

    def _mark_streaming_absent(self, error: Exception) -> None:
        """Remember that this worker has no stream route, for ``STREAM_PROBE_TTL``.

        Extracted from `stream_or_synthesize` to bring it out of the 51-65 line
        "must refactor before merge" band (#13841, CLAUDE_RULES function length).
        Deliberately NOT the instrumented loop: `throughput.start()` runs after
        each `yield`, and that ordering is what keeps consumer back-pressure out
        of the real-time factor. Moving it across the yield would change what the
        metric measures with no test failing, so the split goes around the
        instrumentation rather than through it.
        """
        self._stream_absent_until = time.monotonic() + STREAM_PROBE_TTL
        logger.warning(
            "TTS worker does not serve /tts/synthesize/stream (%s); using the "
            "whole-utterance route for the next %ds",
            error,
            STREAM_PROBE_TTL,
        )

    async def _stream_tracked(
        self, text: str, voice_id: str, language: str, throughput: _SynthesisThroughput, rate: float | None = None
    ) -> AsyncIterator[bytes]:
        """Yield the streamed chunks, timing only the intervals the worker generates in (#12460).

        A worker without the stream route answers 404 before any chunk, so nothing has been
        emitted and ``throughput`` is switched to the blob route for the caller to fall back on.
        After a chunk was emitted the failure is raised: restarting would repeat audio.
        """
        emitted = False
        degraded = self._stream_absent_until > 0.0
        try:
            throughput.start()
            async with aclosing(self.synthesize_stream(text, voice_id, language, rate)) as stream:
                async for chunk in stream:
                    if not emitted and degraded:
                        # Recovery is otherwise silent, leaving an operator
                        # unable to tell which route is in use (#13215 review).
                        logger.info("TTS worker now serves /tts/synthesize/stream; streaming resumed")
                        self._stream_absent_until = 0.0
                    emitted = True
                    throughput.observe(chunk)
                    yield chunk
                    throughput.start()
        except TTSStreamUnsupported as e:
            if emitted:
                raise
            self._mark_streaming_absent(e)
            throughput.route = TtsRoute.BLOB

    async def stream_or_synthesize(
        self, text: str, voice_id: str = "", language: str = "", rate: float | None = None
    ) -> AsyncIterator[bytes]:
        """Yield WAV chunks, degrading to the whole-utterance route (#12886, #13215).

        Prefers ``/tts/synthesize/stream``; a worker that predates it answers 404 before any
        chunk, so the fallback to ``/tts/synthesize`` (one whole-clip chunk) cannot duplicate
        audio. Throughput is reported once on exit (#12460), also when the caller abandons the
        stream, with the clock restarting after each yield so a slow consumer is not billed.
        """
        throughput = _SynthesisThroughput(TtsRoute.STREAM)
        try:
            if not self._streaming_known_absent():
                async with aclosing(self._stream_tracked(text, voice_id, language, throughput, rate)) as chunks:
                    async for chunk in chunks:
                        yield chunk
                if throughput.route is TtsRoute.STREAM:
                    return
            throughput.route = TtsRoute.BLOB
            throughput.start()
            whole = await self.synthesize(text, voice_id=voice_id, language=language, rate=rate)
            throughput.observe(whole)
            yield whole
        finally:
            throughput.report()

    async def clone_voice(self, text: str, reference_audio: bytes) -> bytes:
        """Send text + reference audio to TTS worker; returns WAV bytes."""
        timeout = aiohttp.ClientTimeout(total=SYNTHESIS_TIMEOUT)
        data = aiohttp.FormData()
        data.add_field("text", text)
        data.add_field(
            "reference_audio",
            reference_audio,
            filename="reference.wav",
            content_type="audio/wav",
        )
        client = get_http_client()
        async with client.tracked_request(
            "POST", f"{self.base_url}/tts/clone-voice", data=data, timeout=timeout, guard_egress=EGRESS_POLICY
        ) as resp:
            if resp.status != 200:
                body = await _error_body(resp)
                if resp.status == 422 and _is_unsupported_audio(body):  # #18477: same rejection as create_voice
                    raise TTSReferenceAudioRejected(f"Voice clone rejected the reference audio: {body}")
                raise_for_worker_status(resp.status, body)
            return await resp.read()

    async def list_voices(self) -> list[dict]:
        """The worker's voice profiles; raises ``TTSWorkerUnavailable`` when they cannot be read (#24149).

        An empty list says that no voices are installed, so a worker that cannot be asked must not answer one.
        """
        timeout = aiohttp.ClientTimeout(total=HEALTH_TIMEOUT)
        try:
            client = get_http_client()
            async with client.tracked_request(
                "GET", f"{self.base_url}/voices", timeout=timeout, suppress_error_log=True, guard_egress=EGRESS_POLICY
            ) as resp:
                if resp.status == 200:
                    voices = await resp.json()
                    if isinstance(voices, list) and all(isinstance(voice, dict) for voice in voices):
                        return voices
                    raise ValueError("the answer is not a voice list")
                status = resp.status
        except Exception as e:
            logger.warning("Failed to list voices: %s", type(e).__name__)
            raise TTSWorkerUnavailable("The voice list could not be read") from e
        raise TTSWorkerUnavailable(f"Voice list error {status}")

    async def create_voice(
        self, name: str, audio_bytes: bytes, filename: str = "ref.wav", consent: dict | None = None
    ) -> dict:
        """Create a voice profile from reference audio; *consent* is stored with it on the worker (#23316)."""
        timeout = aiohttp.ClientTimeout(total=SYNTHESIS_TIMEOUT)
        data = aiohttp.FormData()
        data.add_field("name", name)
        if consent is not None:
            data.add_field("consent", json.dumps(consent))
        data.add_field(
            "audio",
            audio_bytes,
            filename=filename,
            content_type="audio/wav",
        )
        client = get_http_client()
        async with client.tracked_request(
            "POST", f"{self.base_url}/voices/create", data=data, timeout=timeout, guard_egress=EGRESS_POLICY
        ) as resp:
            if resp.status != 200:
                body = await _error_body(resp)
                if resp.status == 422 and _is_unsupported_audio(body):
                    raise TTSReferenceAudioRejected(f"Voice create rejected the reference audio: {body}")
                raise_for_worker_status(resp.status, body, "Voice create error")
            return await resp.json()

    async def delete_voice(self, voice_id: str) -> bool:
        """Delete a voice profile; raises ``TTSVoiceInUse`` when a running synthesis holds it (#23315)."""
        timeout = aiohttp.ClientTimeout(total=HEALTH_TIMEOUT)
        try:
            client = get_http_client()
            async with client.tracked_request(
                "DELETE",
                f"{self.base_url}/voices/{voice_id}",
                timeout=timeout,
                suppress_error_log=True,
                guard_egress=EGRESS_POLICY,
            ) as resp:
                if resp.status == 409 and await _carries_code(resp, VOICE_IN_USE_CODE):
                    raise TTSVoiceInUse(voice_id)
                return resp.status == 200
        except TTSVoiceInUse:
            raise
        except Exception as e:
            logger.warning("Failed to delete voice %s: %s", voice_id, e)
        return False


async def _carries_code(resp, code: str) -> bool:
    """True when the worker's error body is ``{"detail": {"code": code, ...}}`` (#23315)."""
    try:
        body = await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, ValueError):  # a non-JSON body; ValueError covers JSONDecodeError
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    return isinstance(detail, dict) and detail.get("code") == code


def get_tts_client() -> TTSClient:
    """Return the singleton TTSClient instance."""
    global _client_instance
    if _client_instance is None:
        _client_instance = TTSClient()
    return _client_instance
