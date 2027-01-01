# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The speech client's errors: how a TTS worker's answer is classified (split from ``tts_client``, #21362).
"""

import json

import aiohttp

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


async def _carries_code(resp, code: str) -> bool:
    """True when the worker's error body is ``{"detail": {"code": code, ...}}`` (#23315)."""
    try:
        body = await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, ValueError):  # a non-JSON body; ValueError covers JSONDecodeError
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    return isinstance(detail, dict) and detail.get("code") == code
