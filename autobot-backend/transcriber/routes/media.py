# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Playback for the browser's media elements, authorised by a ticket cookie (#23668).

The ticket travels in an HttpOnly cookie scoped to one recording's media path, never in the URL, so it does not
reach access logs. There is no router-level ``authenticate``: the element cannot send the login token.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from transcriber import media_ticket
from transcriber.database import Database
from transcriber.deps import (
    authenticate,
    caller_can_access,
    caller_id_of,
    caller_is_admin,
    can_access_transcriber_row,
    get_transcriber_db_from_request,
)
from transcriber.routes.recordings import stream_recording

router = APIRouter(tags=["transcriber-media"])

TICKET_COOKIE = "transcriber_media_ticket"


@router.post("/recordings/{recording_id}/media-ticket", dependencies=[Depends(authenticate)])
async def issue_media_ticket(
    recording_id: int, request: Request, response: Response, db: Database = Depends(get_transcriber_db_from_request)
) -> dict[str, int]:
    """Set the playback cookie for a recording the caller may access; call again before it expires."""
    recording = await db.get_recording(recording_id)
    if not recording or not caller_can_access(recording, request):
        raise HTTPException(404, "Recording not found")
    lifetime = media_ticket.lifetime_seconds()
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        TICKET_COOKIE,
        media_ticket.issue(caller_id_of(request), recording_id, is_admin=caller_is_admin(request)),
        max_age=lifetime,
        path=request.url.path.removesuffix("-ticket"),
        httponly=True,
        samesite="strict",
        secure=https,
    )
    return {"expires_in": lifetime}


@router.get("/recordings/{recording_id}/media")
async def media(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    """Range streaming of the uploaded file, under the same ownership rule as every other route."""
    holder = media_ticket.read(request.cookies.get(TICKET_COOKIE), recording_id)
    if holder is None:
        raise HTTPException(401, {"code": "media_ticket", "message": "Playback needs a new ticket."})
    recording = await db.get_recording(recording_id)
    if not recording or not can_access_transcriber_row(recording, holder.user_id, is_admin=holder.is_admin):
        raise HTTPException(404, "Recording not found")
    return stream_recording(recording, request)
