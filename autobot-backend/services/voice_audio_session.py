# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One live audio session: frames in, utterances found, each recognised in turn (#22986).

The wire format is in ``services/voice_audio_protocol.py``. The receive loop never waits for recognition: finished
utterances wait in a bounded queue for the session's one worker. The recogniser and the sign-in check come from
the route, which is what knows them. Nothing said is written to a log or an audit record, and nothing is stored.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL, record_message_dropped
from services import voice_audio_limits as limits
from services import voice_audio_protocol as protocol
from services.voice_audio_partials import PartialGuesses
from services.voice_audio_protocol import AudioChannel, ChannelEnding, StreamSettings
from voice_processing import providers as speech
from voice_processing import speech_stream
from voice_processing.by_choice import RecognitionRefused, chosen_provider
from voice_processing.hallucination_filter import transcript_text_withheld
from voice_processing.models import AudioInput
from voice_processing.speech_audio import wav_bytes
from voice_processing.speech_detection import SpeechDetectionUnavailable

logger = get_logger(__name__)

#: ``recognise(wav, "audio/wav", language, hint, previous_language=... | partial=True)``: the routes' recognition
#: entry point; a partial is recognised on this server or not at all (None).
Recognise = Callable[..., Awaitable[Optional[dict]]]
#: The close code and reason once the caller may no longer be served; None while they may.
StillAdmitted = Callable[[], Awaitable[Optional[tuple[int, str]]]]

_NOT_CONFIGURED = ChannelEnding(f"speech.{speech.NOT_CONFIGURED}", 4009)
_pause = asyncio.sleep  # between two renewals


def _wav(pcm: bytes) -> bytes:
    """*pcm* as a WAV file, in memory."""
    seconds = len(pcm) / speech_stream.PCM_BYTES_PER_SECOND
    return wav_bytes(AudioInput("live", pcm, STT_SAMPLE_RATE, seconds, "raw", 1, 0.0, {}))


class VoiceAudioSession:
    """The state of one channel, from its first message to its last."""

    def __init__(
        self, websocket: WebSocket, channel: AudioChannel, recognise: Recognise, admitted: StillAdmitted
    ) -> None:
        self._websocket = websocket
        self._channel = channel
        self._recognise = recognise
        self._still_admitted = admitted
        self._settings = StreamSettings()
        self._segmenter: Optional[speech_stream.SpeechSegmenter] = None
        self._partials: Optional[PartialGuesses] = None
        self._queue = BoundedEventQueue(limits.PENDING_UTTERANCES, name="voice utterance queue")
        self._audio_rate = limits.Allowance(limits.RATE_FACTOR, limits.BURST_SECONDS)
        burst = limits.MESSAGES_PER_SECOND * limits.BURST_SECONDS
        self._message_rate = limits.Allowance(limits.MESSAGES_PER_SECOND, burst)
        self._external = False
        self._opened_at = time.monotonic()
        self._utterances = 0
        self._audio_bytes = 0

    def summary(self, ending: Optional[ChannelEnding]) -> dict:
        """What the log and the audit may carry: codes, counts and durations."""
        return {
            "code": ending.code if ending else "",
            "utterances": self._utterances,
            "audio_seconds": round(self._audio_bytes / speech_stream.PCM_BYTES_PER_SECOND, 1),
            "seconds": round(time.monotonic() - self._opened_at, 1),
        }

    async def _receive(self) -> dict:
        message = await asyncio.wait_for(self._websocket.receive(), limits.IDLE_SECONDS)
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code") or 1000)
        return message

    async def open(self) -> Optional[ChannelEnding]:
        """Everything before audio is taken: the recogniser, the ``start`` and the speech detector."""
        try:
            self._external = await chosen_provider() is not None
        except RecognitionRefused:
            return _NOT_CONFIGURED
        try:
            first = await self._receive()
        except asyncio.TimeoutError:
            return protocol.IDLE
        settings = protocol.parse_start(protocol.parse_control(first.get("text")))
        if settings is None:
            return protocol.BAD_FRAME
        self._settings = settings
        try:
            self._segmenter = await speech_stream.open_live_segmenter(settings.silence_ms)
        except SpeechDetectionUnavailable:
            return protocol.NO_DETECTOR
        self._partials = PartialGuesses(self._channel, self._segmenter, self._guess, local=not self._external)
        await self._channel.send(self._ready())
        return None

    def _ready(self) -> dict:
        return {
            "type": "ready",
            "max_frame_bytes": limits.MAX_FRAME_BYTES,
            "max_utterance_seconds": speech_stream.MAX_UTTERANCE_SECONDS,
            "partials": self._partials.enabled,
        }

    async def serve(self, slot: limits.SessionSlot) -> ChannelEnding:
        """Open and run, with the slot renewed and the caller asked about from here to the end."""
        tasks = {asyncio.create_task(self._watch(slot)), asyncio.create_task(self._open_and_run())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return done.pop().result()
        finally:
            for task in tasks:
                task.cancel()
            if self._partials:  # first: it leaves the process-wide set before anything is waited for
                await self._partials.close()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _open_and_run(self) -> ChannelEnding:
        return await self.open() or await self.run()

    async def run(self) -> ChannelEnding:
        """Take audio until the page leaves or a limit is met."""
        tasks = {asyncio.create_task(self._read()), asyncio.create_task(self._recognise_queued())}
        try:
            done, _ = await asyncio.wait(tasks, timeout=limits.MAX_SESSION_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            return done.pop().result() if done else protocol.SESSION_ENDED
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _read(self) -> ChannelEnding:
        while True:
            try:
                message = await self._receive()
            except asyncio.TimeoutError:
                if self._partials.finals_waiting:  # a page may be silent while it waits for its words
                    continue
                return protocol.IDLE
            if not self._message_rate.admits(1):
                return protocol.TOO_FAST
            data = message.get("bytes")
            if data is not None:
                ending = await self._on_audio(data)
            else:
                ending = await self._on_control(protocol.parse_control(message.get("text")))
            if ending:
                return ending

    async def _on_audio(self, data: bytes) -> Optional[ChannelEnding]:
        if not data or len(data) > limits.MAX_FRAME_BYTES or len(data) % 2:
            return protocol.BAD_FRAME
        if not self._audio_rate.admits(len(data) / speech_stream.PCM_BYTES_PER_SECOND):
            return protocol.TOO_FAST
        self._audio_bytes += len(data)
        await self._publish(await self._segmenter.hear(data))
        self._partials.consider()
        return None

    async def _on_control(self, message: Optional[dict]) -> Optional[ChannelEnding]:
        kind = message["type"] if message else ""
        if kind == "ping":
            await self._channel.send({"type": "pong"})
        elif kind == "config" and self._settings.update(message):
            self._segmenter.silence_ms = speech_stream.clamp_silence_ms(self._settings.silence_ms)
        elif kind == "stop":
            await self._publish(self._segmenter.flush())
        elif kind == "reset":
            await self._publish(self._segmenter.reset())
        else:
            return protocol.BAD_FRAME
        return None

    async def _publish(self, events: list) -> None:
        """Tell the page what changed, and queue what is to be recognised."""
        for event in events:
            payload = {"type": event.kind, "utterance": event.utterance}
            if event.kind != speech_stream.SPEECH_END:
                await self._channel.send(payload)
                continue
            await self._channel.send({**payload, "cut": event.cut})
            await self._queue_utterance(event.utterance, event.audio)

    async def _queue_utterance(self, utterance: int, audio: bytes) -> None:
        try:
            self._queue.put_nowait((utterance, audio))
        except asyncio.QueueFull:
            record_message_dropped(DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL)  # the newest is the one refused
            await self._error("voice.recognition_behind", utterance)
        else:
            self._partials.finals_waiting += 1

    async def _error(self, code: str, utterance: int) -> None:
        await self._channel.error(code, utterance=utterance, pending=self._queue.qsize())

    async def _recognise_queued(self) -> ChannelEnding:
        """The finals, in the order the utterances were spoken."""
        while True:
            utterance, audio = await self._queue.get()
            ending = await self._final(utterance, audio)
            self._partials.finals_waiting -= 1
            if ending:
                return ending

    async def _recognised(self, audio: bytes) -> dict:
        said = self._settings
        heard = partial(self._recognise, _wav(audio), "audio/wav", said.language, said.hint)
        with transcript_text_withheld():
            return await limits.run_recognition(
                partial(heard, previous_language=said.previous), stops_with_caller=self._external
            )

    async def _guess(self, audio: bytes) -> Optional[dict]:
        said = self._settings
        heard = partial(self._recognise, _wav(audio), "audio/wav", said.language, said.hint, partial=True)
        return await limits.run_recognition(heard, stops_with_caller=False, guess=True)

    async def _final(self, utterance: int, audio: bytes) -> Optional[ChannelEnding]:
        try:
            result = await self._recognised(audio)
        except limits.RecognitionsFull:
            record_message_dropped(DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL)
            await self._error("voice.recognition_behind", utterance)
        except RecognitionRefused as refused:
            if refused.code == speech.NOT_CONFIGURED:
                return _NOT_CONFIGURED
            await self._error(f"speech.{refused.code}" if refused.code else "voice.recognition_failed", utterance)
        except Exception as exc:  # noqa: BLE001 - one utterance's failure does not end the session
            logger.warning("A live utterance was not recognised: %s", type(exc).__name__)
            await self._error("voice.recognition_failed", utterance)
        else:
            self._utterances += 1
            final = {"type": "final", "utterance": utterance, "pending": self._queue.qsize()}
            await self._channel.send({**result, **final})
        return None

    async def _watch(self, slot: limits.SessionSlot) -> ChannelEnding:
        """Renew the slot, and ask again whether the caller may still be served."""
        while True:
            await _pause(limits.renewal_seconds())
            if ending := await slot.beat():
                return ending
            if refused := await self._still_admitted():
                self._drop_queued()
                return protocol.WITHDRAWN[refused[0]]

    def _drop_queued(self) -> None:
        """Nothing that waits is recognised for a caller who may no longer be served."""
        while not self._queue.empty():
            self._queue.get_nowait()


async def serve_audio(websocket: WebSocket, user_id: str, recognise: Recognise, admitted: StillAdmitted) -> dict:
    """Serve one accepted channel to its end; what happened, as counts and codes."""
    channel = AudioChannel(websocket)
    session = VoiceAudioSession(websocket, channel, recognise, admitted)
    slot = limits.SessionSlot(user_id)
    ending = None
    try:
        ending = await slot.take() or await session.serve(slot)
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "voice_audio_stream_ws")
    except Exception as exc:  # noqa: BLE001 - the page is told a code, the log the kind
        logger.error("The live audio channel failed: %s", type(exc).__name__)
        ending = protocol.UNAVAILABLE
    finally:
        await slot.release()
    if ending:
        await channel.end(ending)
    summary = session.summary(ending)
    logger.info("Live audio session of %s ended: %s", user_id, summary)
    return summary
