# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How fast the speech worker produced its audio (#12460): the one place a synthesis is recorded.

Used by ``services/tts_client.py``, once per synthesis.
"""

import io
import time
import wave

from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.tts import REALTIME_FACTOR_FLOOR, TtsRoute

logger = get_logger(__name__)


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


class SynthesisThroughput:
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

        A synthesis that produced no measurable audio (refused, failed or cancelled before the first chunk,
        or an unparseable payload) carries no rate and is skipped rather than recorded as a 0.0x outlier. One
        that delivered audio and then failed keeps the rate of what it produced.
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
