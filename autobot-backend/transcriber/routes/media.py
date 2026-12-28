# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The recording's file for playback, authorised by a ticket cookie or by the login (#23668).

The ticket travels in an HttpOnly cookie, one per recording, sent only to the transcriber's paths and never in
the URL, so it does not reach access logs. Signing out drops every one of
them. There is no router-level ``authenticate``: a media element cannot send the login token.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from auth_middleware import get_current_user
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
from transcriber.media_ticket import TicketHolder
from transcriber.routes.recordings import stream_recording

router = APIRouter(tags=["transcriber-media"])

TICKET_COOKIE_PREFIX = "transcriber_media_"


def ticket_cookie(recording_id: int) -> str:
    return f"{TICKET_COOKIE_PREFIX}{recording_id}"


def _cookie_path(request: Request) -> str:
    """The transcriber's mount path as this request reached it, so one request can drop every ticket."""
    path = request.url.path
    marker = "/media-tickets" if path.endswith("/media-tickets") else "/recordings/"
    return path[: path.rindex(marker)] or "/"


@router.post("/recordings/{recording_id}/media-ticket", dependencies=[Depends(authenticate)])
async def issue_media_ticket(
    recording_id: int, request: Request, response: Response, db: Database = Depends(get_transcriber_db_from_request)
) -> dict[str, int]:
    """Set the playback cookie for a recording the caller may access; call again before it expires."""
    recording = await db.get_recording(recording_id)
    if not recording or not caller_can_access(recording, request):
        raise HTTPException(404, "Recording not found")
    owned_id = int(recording["id"])  # the stored row's own id, not the request's text, names the cookie
    lifetime = media_ticket.lifetime_seconds()
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        ticket_cookie(owned_id),
        media_ticket.issue(caller_id_of(request), owned_id, is_admin=caller_is_admin(request)),
        max_age=lifetime,
        path=_cookie_path(request),
        httponly=True,
        samesite="strict",
        secure=https,
    )
    return {"expires_in": lifetime}


@router.delete("/media-tickets", status_code=204)
async def drop_media_tickets(request: Request) -> Response:
    """Expire every playback cookie the browser sent: called on sign-out, when the login may already be gone."""
    response = Response(status_code=204)
    for name in request.cookies:
        if name.startswith(TICKET_COOKIE_PREFIX):
            response.delete_cookie(name, path=_cookie_path(request), httponly=True, samesite="strict")
    return response


async def playback_caller(recording_id: int, request: Request) -> TicketHolder:
    """Who asks for the file: the holder of a ticket for this recording, else the signed-in caller."""
    holder = media_ticket.read(request.cookies.get(ticket_cookie(recording_id)), recording_id)
    if holder is not None:
        return holder
    try:
        authenticate(request, await get_current_user(request))
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        raise HTTPException(401, {"code": "media_ticket", "message": "Playback needs a new ticket."}) from None
    return TicketHolder(caller_id_of(request), caller_is_admin(request))


@router.get("/recordings/{recording_id}/audio/chunks")
async def audio_chunks(
    recording_id: int,
    request: Request,
    holder: TicketHolder = Depends(playback_caller),
    db: Database = Depends(get_transcriber_db_from_request),
):
    """Range streaming of the uploaded file, under the same ownership rule as every other route."""
    recording = await db.get_recording(recording_id)
    if not recording or not can_access_transcriber_row(recording, holder.user_id, is_admin=holder.is_admin):
        raise HTTPException(404, "Recording not found")
    return stream_recording(recording, request)
