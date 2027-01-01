# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice Stream WebSocket Endpoint (#1031, #1319)

Provides a bidirectional WebSocket for voice conversations.
Supports full-duplex mode AND sentence-level streaming TTS for all modes.

Protocol (JSON messages):
  Client -> Server:
    {"type": "barge_in"}              - User interrupted TTS playback
    {"type": "transcript", "text": "...", "final": true/false}
    {"type": "start_listening"}       - Client started STT capture
    {"type": "stop_listening"}        - Client stopped STT capture
    {"type": "speak", "text": "..."}  - Full-text TTS (cancels active, for duplex)
    {"type": "speak_sentence", "text": "...", "voice_id": "..."}  - Queue sentence (#1319)
    {"type": "flush"}                 - Signal end of sentence stream (#1319)
    {"type": "ping"}
  The connection asks the same right and offers the same voices as the routes (api/voice_access.py, #24385):
  without the right it is closed with 4003, and a frame naming a voice that is not offered is answered with an
  error "voice.not_offered" and its "tts_end", and is not spoken.
  A "speak" or "speak_sentence" text over AUTOBOT_VOICE_MAX_TEXT_CHARS is answered with an error
  "voice.text_too_long" and a "tts_end", and is not spoken (#24405).
  "speak" and "speak_sentence" may carry "sentence_id" (a string, at most 64 characters); every answer about
  that sentence carries it back, a refusal included.

  Server -> Client:
    {"type": "state", "state": "idle|listening|processing|speaking"}
    {"type": "tts_start", "text": "...", "X-Synthetic-Audio": "ai-generated"}
                                           - TTS synthesis beginning; the marker says the audio is generated (#23316)
    {"type": "tts_audio", "data": "<base64>", "chunk": N}
    {"type": "tts_end"}                     - TTS playback complete
    {"type": "error", "message": "...", "code": "..."}
                                           - a failed synthesis also carries "text" and "audio_sent", so the client
                                             can say the sentence another way when none of it was heard (#13299)
    {"type": "pong"}
"""

import asyncio
import base64
from collections.abc import Callable
from contextlib import aclosing

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketState

from api.voice_access import VOICE_NOT_OFFERED_CODE, OfferedVoices, may_speak
from api.voice_failures import SPEECH_SERVICE_DOWN, SPEECH_UNAVAILABLE_CODE
from api.ws_security import enforce_ws_origin
from auth_middleware import authenticate_websocket
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.auth.permissions import role_value
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL, record_message_dropped
from autobot_shared.websocket_subprotocol import accept_websocket
from services import speech_output
from services.synthetic_audio import mark_synthetic

logger = get_logger(__name__)
router = APIRouter()

#: Sentences queued per connection for synthesis; a client sending more waits at the bound (#23256).
SENTENCE_QUEUE_MAX = env_int_clamped("AUTOBOT_VOICE_SENTENCE_QUEUE_MAX", 256, 1, 100_000)


async def _send_json(ws: WebSocket, data: dict) -> bool:
    """Send JSON message to WebSocket client. Returns False if disconnected."""
    try:
        if ws.client_state == WebSocketState.CONNECTED:
            await ws.send_json(data)
            return True
    except Exception:
        logger.debug("Suppressed exception", exc_info=True)
    return False


def _sentence_ref(msg: dict) -> dict[str, str]:
    """The client's id for a sentence, as answers carry it; empty when it sent none that can be echoed."""
    sentence_id = msg.get("sentence_id")
    return {"sentence_id": sentence_id} if isinstance(sentence_id, str) and 0 < len(sentence_id) <= 64 else {}


async def _send_synthesis_failed(
    ws: WebSocket, text: str, audio_sent: bool, cancel_event: asyncio.Event, ref: dict[str, str]
) -> None:
    """Say that *text* could not be synthesised, with a fixed code: the error's own text stays in the log (#13299)."""
    if cancel_event.is_set():  # an interrupted sentence must not be said again
        return
    await _send_json(
        ws,
        {
            "type": "error",
            "code": SPEECH_UNAVAILABLE_CODE,
            "message": "Speech synthesis failed",
            "text": text,
            "audio_sent": audio_sent,
            **ref,
        },
    )


async def _stream_chunks_pipelined(
    ws: WebSocket,
    text: str,
    cancel_event: asyncio.Event,
    voice_id: str = "",
    language: str = "",
    ref: dict[str, str] | None = None,
) -> None:
    """Stream TTS audio for *text*, forwarding each ~250ms mini-WAV chunk
    from the worker the instant it is produced (#12501).

    The TTS worker now streams incrementally (pocket-tts
    ``generate_audio_stream``, see ``tts_client.synthesize_stream``), so
    the client-side text pre-splitting and N-chunks-ahead pipelining this
    function used to do (#6752) are no longer needed for latency: the
    first audio arrives well under a second regardless of utterance
    length, straight from the worker's own chunking.

    Shared by both ``_synthesize_and_stream`` (full-duplex ``speak``)
    and ``_tts_queue_worker`` (streaming ``speak_sentence``).

    The chunks come from ``services/speech_output.py``, marked as synthetic (#24405).

    Sends ``tts_start`` before the first chunk and ``tts_end`` after the
    last, keeping the WS protocol consistent (#1535, #1536).
    *cancel_event* is checked BETWEEN chunks so barge-in can interrupt
    mid-stream (#1527); the underlying HTTP stream to the worker is
    always closed via ``aclosing``, which the worker's
    ``_stream_synthesis_async`` uses to set a cooperative
    ``threading.Event`` cancel flag — so a cancelled/disconnected client
    does not leave the worker generating (and holding the model lock for)
    audio no one will hear (#12501).
    """
    ref = ref or {}
    await _send_json(ws, mark_synthetic({"type": "tts_start", "text": text, **ref}))  # #23316

    if not text:
        await _send_json(ws, {"type": "tts_end", **ref})
        return

    index = 0
    try:
        # inside the try: a sentence that has started must be ended
        async with aclosing(speech_output.wav_chunks(text, voice_id=voice_id, language=language)) as stream:
            async for wav_bytes in stream:
                if cancel_event.is_set():
                    logger.debug("TTS cancelled mid-stream at chunk %d", index)
                    break
                audio_b64 = base64.b64encode(wav_bytes).decode("ascii")
                if not await _send_json(ws, {"type": "tts_audio", "data": audio_b64, "chunk": index + 1, **ref}):
                    break
                index += 1
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("TTS streaming error: %s", e)
        await _send_synthesis_failed(ws, text, index > 0, cancel_event, ref)
    else:
        if index == 0:  # a stream with no audio raises nothing, and would end in silence (#13299)
            logger.warning("TTS stream held no audio")
            await _send_synthesis_failed(ws, text, False, cancel_event, ref)

    await _send_json(ws, {"type": "tts_end", **ref})


async def _synthesize_and_stream(
    ws: WebSocket,
    text: str,
    cancel_event: asyncio.Event,
    voice_id: str = "",
    language: str = "",
    ref: dict[str, str] | None = None,
) -> None:
    """Synthesize TTS for full text and stream to client (#1031)."""
    await _stream_chunks_pipelined(ws, text, cancel_event, voice_id=voice_id, language=language, ref=ref)


async def _tts_queue_worker(
    ws: WebSocket,
    queue: BoundedEventQueue,
    cancel_event: asyncio.Event,
) -> None:
    """Drain sentence queue, streaming each sentence's audio as it arrives (#1319, #12501).

    Receives (text, voice_id, language[, sentence ref]) tuples; None is the flush
    sentinel (no-op since _stream_chunks_pipelined sends tts_end).
    """
    while True:
        item = await queue.get()
        if item is None:
            continue
        text, voice_id, language, *ref = item
        if cancel_event.is_set():  # interrupted: not said, but the client still hears that it ended
            await _send_json(ws, {"type": "tts_end", **(ref[0] if ref else {})})
            continue
        await _stream_chunks_pipelined(
            ws,
            text,
            cancel_event,
            voice_id=voice_id,
            language=language,
            ref=ref[0] if ref else None,
        )


async def _cancel_active_tts(
    cancel_event: asyncio.Event,
    tts_task: asyncio.Task | None,
) -> None:
    """Cancel any active TTS task for barge-in interruption (#1031)."""
    cancel_event.set()
    await _stop_task(tts_task)
    cancel_event.clear()


async def _stop_task(task: asyncio.Task | None) -> None:
    """Cancel *task* if it is still running, and wait until it has stopped."""
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _start_tts_stream(
    ws: WebSocket,
    text: str,
    cancel_event: asyncio.Event,
    set_state_fn,
    get_state_fn,
    voice_id: str = "",
    language: str = "",
    ref: dict[str, str] | None = None,
    is_latest: Callable[[], bool] = lambda: True,
) -> asyncio.Task | None:
    """Start TTS synthesis and stream audio to client (#1031). *is_latest* turns False when another replaces it."""
    if not text:
        return None
    cancel_event.clear()
    await set_state_fn("speaking")
    task = asyncio.create_task(
        _synthesize_and_stream(
            ws,
            text,
            cancel_event,
            voice_id=voice_id,
            language=language,
            ref=ref,
        )
    )

    async def _on_done(t: asyncio.Task) -> None:
        try:
            await t
        except asyncio.CancelledError:  # a cancelled task sends no end of its own, and the client waits for one
            await _send_json(ws, {"type": "tts_end", **(ref or {})})
        except Exception:
            pass
        if is_latest() and get_state_fn() == "speaking":  # a replaced reply must not idle the new one
            await set_state_fn("idle")

    fire_and_forget(_on_done(task), name="voice-tts-completion-watcher")
    return task


async def _drain_sentence_queue(queue: BoundedEventQueue) -> None:
    """Clear pending sentences from queue on barge-in (#1319)."""
    while not queue.empty():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            break


async def _handle_barge_in(ws: WebSocket, ctx: dict, tts_task: "asyncio.Task | None") -> None:
    """Handle barge-in: cancel active TTS, drain queue, restart worker. Ref: #2735."""
    logger.debug("Barge-in received")
    await _cancel_active_tts(ctx["cancel_tts"], tts_task)
    # Cancel in-flight queue worker to interrupt synthesis (#1319)
    worker = ctx.get("queue_worker_task")
    if worker and not worker.done():
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
    await _drain_sentence_queue(ctx["sentence_queue"])
    # Restart queue worker for future sentences
    ctx["queue_worker_task"] = asyncio.create_task(_tts_queue_worker(ws, ctx["sentence_queue"], ctx["cancel_tts"]))
    await ctx["set_state"]("listening")


async def _queue_sentence(msg: dict, ws: WebSocket, queue: BoundedEventQueue) -> None:
    """Queue a sentence without waiting: a full queue must not stall the receive loop (barge-in drains it)."""
    text = msg.get("text", "").strip()
    if not text:
        return
    language = msg.get("language", "")
    try:
        queue.put_nowait((text, msg.get("voice_id", ""), language, _sentence_ref(msg)))
    except asyncio.QueueFull:
        record_message_dropped(DROP_NS_QUEUES, DROP_REASON_QUEUE_FULL)  # #23256: a rejected sentence is a counted drop
        refusal = {"type": "error", "code": "sentence_queue_full", "message": "Sentence queue is full"}
        await _send_json(ws, {**refusal, **_sentence_ref(msg)})


async def _asks_offered_voice(msg: dict, ws: WebSocket, ctx: dict) -> bool:
    """False, with the client told, when this frame's sentence is not to be spoken in the voice it names.

    Judged on the voice the frame asked for, before ``resolve_voice_id`` fills in the personality's.
    """
    voice_id, text = str(msg.get("voice_id") or ""), msg.get("text", "").strip()
    if not voice_id or not text:
        return True
    try:
        if await ctx["offered_voices"].offers(voice_id):
            return True
    except SPEECH_SERVICE_DOWN as exc:
        logger.warning("The voices could not be listed: %s", type(exc).__name__)
        await _send_synthesis_failed(ws, text, False, ctx["cancel_tts"], _sentence_ref(msg))
        await _send_json(ws, {"type": "tts_end", **_sentence_ref(msg)})  # the page waits until the sentence ends
        return False
    refusal = {"type": "error", "code": VOICE_NOT_OFFERED_CODE, "message": "That voice is not available"}
    await _send_json(ws, {**refusal, **_sentence_ref(msg)})
    await _send_json(ws, {"type": "tts_end", **_sentence_ref(msg)})  # a page opened before this waits for it
    return False


async def _fits_limit(msg: dict, ws: WebSocket) -> bool:
    """False, with the client told and the sentence ended, for a text over the limit (#24405)."""
    try:
        speech_output.admit(msg.get("text", "").strip())
    except speech_output.SpeechTextTooLong:
        ref = _sentence_ref(msg)
        refusal = {"type": "error", "code": speech_output.TEXT_TOO_LONG_CODE}
        await _send_json(ws, {**refusal, "message": speech_output.text_too_long_message(), **ref})
        await _send_json(ws, {"type": "tts_end", **ref})  # the page waits until the sentence ends
        return False
    return True


async def _refuse_unresolved(exc: BaseException, msg: dict, ws: WebSocket) -> None:
    """Tell the client why no provider can be asked for this sentence, and end it."""
    ref = _sentence_ref(msg)
    if isinstance(exc, speech_output.SpeechOutputNotConfigured):
        refusal = {"type": "error", "code": speech_output.SPEECH_NOT_CONFIGURED_CODE, **ref}
        await _send_json(ws, {**refusal, "message": speech_output.SPEECH_NOT_CONFIGURED_MESSAGE})
    else:
        logger.warning("The speech provider could not be resolved: %s", type(exc).__name__)
        await _send_synthesis_failed(ws, msg.get("text", "").strip(), False, asyncio.Event(), ref)
    await _send_json(ws, {"type": "tts_end", **ref})  # the page waits until the sentence ends


async def _speech_configured(msg: dict, ws: WebSocket) -> bool:
    """False, with the client told and the sentence ended, while no provider can be asked (#23066)."""
    if not msg.get("text", "").strip():
        return True
    try:
        await asyncio.to_thread(speech_output.resolve_tts_provider)
    except SPEECH_SERVICE_DOWN as exc:  # none chosen, which is one of these, or the chosen one is not there
        await _refuse_unresolved(exc, msg, ws)
        return False
    return True


async def _speaks_language(msg: dict, ws: WebSocket) -> bool:
    """False, with the client told and the sentence ended, for a voice turn that cannot be spoken (#20113)."""
    try:
        await asyncio.to_thread(speech_output.admit_turn_language, str(msg.get("turn_language") or ""))
    except speech_output.SpeechLanguageNotSpoken as exc:
        ref = _sentence_ref(msg)
        refusal = {"type": "error", "code": speech_output.LANGUAGE_NOT_SPOKEN_CODE, "message": str(exc)}
        await _send_json(ws, {**refusal, **ref})
        await _send_json(ws, {"type": "tts_end", **ref})
        return False
    except SPEECH_SERVICE_DOWN as exc:  # the choice was cleared since the first check
        await _refuse_unresolved(exc, msg, ws)
        return False
    return True


async def _admits(msg: dict, ws: WebSocket, ctx: dict) -> bool:
    """Whether this frame's sentence is spoken: a provider is chosen, then access, the limit and the language."""
    return (
        await _speech_configured(msg, ws)
        and await _asks_offered_voice(msg, ws, ctx)
        and await _fits_limit(msg, ws)
        and await _speaks_language(msg, ws)
    )


async def _handle_ws_message(
    msg: dict,
    ws: WebSocket,
    ctx: dict,
) -> asyncio.Task | None:
    """Dispatch a single WebSocket message. Returns updated tts_task.

    ctx keys: cancel_tts, tts_task, sentence_queue, current_state,
    set_state, get_state.
    """
    msg_type = msg.get("type", "")
    tts_task = ctx["tts_task"]

    if msg_type == "barge_in":
        await _handle_barge_in(ws, ctx, tts_task)

    elif msg_type == "start_listening":
        if ctx["get_state"]() == "speaking":
            await _cancel_active_tts(ctx["cancel_tts"], tts_task)
        await ctx["set_state"]("listening")

    elif msg_type == "stop_listening":
        await ctx["set_state"]("idle")

    elif msg_type == "transcript":
        text = msg.get("text", "").strip()
        if msg.get("final", False) and text:
            await ctx["set_state"]("processing")

    elif msg_type == "speak":
        language = msg.get("language", "")
        text = msg.get("text", "").strip()
        if text:  # it replaces a "speak" still streaming; the sentence queue goes on
            ctx["reply_seq"] = ctx.get("reply_seq", 0) + 1  # before anything of the old one can run
            await _stop_task(tts_task)
        if not await _admits(msg, ws, ctx):
            text = ""  # refused: nothing starts
            await ctx["set_state"]("idle")
        seq = ctx.get("reply_seq", 0)
        result = await _start_tts_stream(
            ws,
            text,
            ctx["cancel_tts"],
            ctx["set_state"],
            ctx["get_state"],
            voice_id=msg.get("voice_id", ""),
            language=language,
            ref=_sentence_ref(msg),
            is_latest=lambda: ctx.get("reply_seq", 0) == seq,
        )
        if result is not None:
            tts_task = result

    elif msg_type == "speak_sentence" and await _admits(msg, ws, ctx):
        await _queue_sentence(msg, ws, ctx["sentence_queue"])

    elif msg_type == "flush":
        ctx["sentence_queue"].put_overbound(None)  # sentinel: never blocks the receive loop

    elif msg_type == "ping":
        await _send_json(ws, {"type": "pong"})

    return tts_task


async def _cleanup_ws_tasks(
    queue_worker_task: asyncio.Task | None,
    cancel_tts: asyncio.Event,
    tts_task: asyncio.Task | None,
) -> None:
    """Cancel background tasks on WebSocket close (#1319)."""
    if queue_worker_task and not queue_worker_task.done():
        queue_worker_task.cancel()
        try:
            await queue_worker_task
        except asyncio.CancelledError:
            pass
    cancel_tts.set()
    if tts_task and not tts_task.done():
        tts_task.cancel()


def _refused_connection(websocket: WebSocket, user: dict | None) -> tuple[int, str] | None:
    """The close code and reason of a connection that is not taken; None for one that is."""
    if user is None:
        return 4001, "Authentication required"
    security_layer = websocket.app.state.security_layer
    if may_speak(security_layer, user):
        return None
    security_layer.audit_log("voice_speak", role_value(user.get("role")), "denied", {"reason": "permission_denied"})
    return 4003, "Voice permission required"


@router.websocket("/stream")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_stream_ws",
    error_code_prefix="VOICE_STREAM",
)
async def voice_stream_ws(websocket: WebSocket) -> None:
    """Full-duplex voice conversation WebSocket (#1031, #1319)."""
    if not await enforce_ws_origin(websocket):
        return
    # #15745: matches api/websockets.py's convention (#2818) -- authenticate
    # before accepting, but accept-then-close on rejection so the client gets
    # a real close frame (code + reason) rather than an HTTP 403 (#12366).
    user = await authenticate_websocket(websocket)
    refused = _refused_connection(websocket, user)
    await accept_websocket(websocket)
    if refused:
        await websocket.close(code=refused[0], reason=refused[1])
        return
    logger.info("Voice stream WebSocket connected")

    cancel_tts = asyncio.Event()
    tts_task: asyncio.Task | None = None
    sentence_queue = BoundedEventQueue(SENTENCE_QUEUE_MAX, name="voice sentence queue")
    queue_worker_task: asyncio.Task | None = None
    current_state = "idle"

    async def _set_state(new_state: str) -> None:
        nonlocal current_state
        current_state = new_state
        await _send_json(websocket, {"type": "state", "state": new_state})

    ctx = {
        "cancel_tts": cancel_tts,
        "tts_task": tts_task,
        "sentence_queue": sentence_queue,
        "queue_worker_task": queue_worker_task,
        "set_state": _set_state,
        "get_state": lambda: current_state,
        "offered_voices": OfferedVoices(user, speech_output.resolve_tts_provider),
    }

    try:
        queue_worker_task = asyncio.create_task(_tts_queue_worker(websocket, sentence_queue, cancel_tts))
        ctx["queue_worker_task"] = queue_worker_task
        await _set_state("idle")
        while True:
            msg = await websocket.receive_json()
            tts_task = await _handle_ws_message(msg, websocket, ctx)
            ctx["tts_task"] = tts_task

    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "voice_stream_ws")
    except Exception as e:
        logger.error("Voice stream WebSocket error: %s", e)
        await _send_json(websocket, {"type": "error", "message": "Operation failed"})
    finally:
        await _cleanup_ws_tasks(ctx.get("queue_worker_task"), cancel_tts, tts_task)
        logger.info("Voice stream WebSocket closed")
