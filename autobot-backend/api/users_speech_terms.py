# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The caller's own speech terms (#20099), under ``/api/users``.

- GET /api/users/me/speech-terms
- PUT /api/users/me/speech-terms

There is no user id in either: a caller reaches only their own list.
"""

from typing import Dict

from fastapi import APIRouter, Depends, HTTPException
from redis.exceptions import RedisError

from api.schemas_speech_terms import SpeechTermsResponse, SpeechTermsUpdate
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import with_error_handling
from autobot_shared.logging_manager import get_logger
from services.user_speech_terms import MAX_TERM_CHARS, MAX_TERMS, TermsRefused, read_terms, save_terms

logger = get_logger(__name__)

router = APIRouter()

_REFUSED_MESSAGE = "The terms were not saved: check their number, length and characters"
_STORE_MESSAGE = "The terms are not available right now"


def _owner(current_user: Dict) -> str:
    """The id that also owns the caller's recordings."""
    from transcriber.deps import resolve_user_id  # here: the transcriber package is not needed to import this

    return resolve_user_id(current_user)


def _answer(terms: list[str]) -> SpeechTermsResponse:
    return SpeechTermsResponse(terms=terms, max_terms=MAX_TERMS, max_chars=MAX_TERM_CHARS)


def _unavailable(exc: Exception) -> HTTPException:
    logger.error("The speech terms store failed: %s", type(exc).__name__)
    return HTTPException(status_code=503, detail=_STORE_MESSAGE)


@router.get("/me/speech-terms", response_model=SpeechTermsResponse)
@with_error_handling()
async def get_speech_terms(current_user: Dict = Depends(get_current_user)) -> SpeechTermsResponse:
    """The caller's terms."""
    try:
        return _answer(await read_terms(_owner(current_user)))
    except (RedisError, ValueError) as exc:
        raise _unavailable(exc) from exc


@router.put("/me/speech-terms", response_model=SpeechTermsResponse)
@with_error_handling()
async def put_speech_terms(
    body: SpeechTermsUpdate, current_user: Dict = Depends(get_current_user)
) -> SpeechTermsResponse:
    """Replace the caller's terms."""
    try:
        return _answer(await save_terms(_owner(current_user), body.terms))
    except TermsRefused as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": _REFUSED_MESSAGE}) from exc
    except RedisError as exc:
        raise _unavailable(exc) from exc
