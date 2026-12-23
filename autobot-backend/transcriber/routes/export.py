# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/export.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Export route — DOCX, PDF, SRT, VTT."""

import re
import urllib.parse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from transcriber.database import Database
from transcriber.deps import authenticate, caller_can_access, get_transcriber_db_from_request
from transcriber.export.segments import build_segment_list
from transcriber.models import TranscriberExportRequest

router = APIRouter(tags=["transcriber-export"], dependencies=[Depends(authenticate)])


_MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "srt": "text/plain; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
}
_EXT = {"docx": "docx", "pdf": "pdf", "srt": "srt", "vtt": "vtt"}


async def _stored_summary(db: Database, recording_id: int, body: TranscriberExportRequest) -> str | None:
    """The stored analysis the export asked for; subtitle formats carry the transcript only."""
    if body.format in ("srt", "vtt") and (body.summary or not body.include_transcript):
        raise HTTPException(400, "A summary can be exported as DOCX or PDF")
    if not body.summary:
        return None
    for row in await db.list_analyses(recording_id):
        if row["action"] == body.summary:
            return row["content"]
    raise HTTPException(404, "No stored summary for this recording")


@router.post("/recordings/{recording_id}/export")
async def export_recording(
    recording_id: int,
    body: TranscriberExportRequest,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    fmt = body.format
    summary = await _stored_summary(db, recording_id, body)
    segments = await build_segment_list(recording_id, db) if body.include_transcript else []
    title = rec["filename"]

    if fmt == "srt":
        from transcriber.export.srt_export import segments_to_srt

        content = segments_to_srt(segments, include_speaker=body.include_speaker_names).encode("utf-8")
    elif fmt == "vtt":
        from transcriber.export.vtt_export import segments_to_vtt

        content = segments_to_vtt(segments, include_speaker=body.include_speaker_names).encode("utf-8")
    elif fmt == "docx":
        from transcriber.export.docx_export import build_docx

        content = build_docx(
            title,
            segments,
            include_timestamps=body.include_timestamps,
            include_notes=body.include_notes,
            include_speaker_names=body.include_speaker_names,
            summary=summary,
        )
    elif fmt == "pdf":
        from transcriber.export.pdf_export import build_pdf

        content = build_pdf(
            title,
            segments,
            include_timestamps=body.include_timestamps,
            include_notes=body.include_notes,
            include_speaker_names=body.include_speaker_names,
            summary=summary,
        )
    else:
        raise HTTPException(400, f"Unknown format: {fmt}")

    # Sanitize filename to prevent header injection
    safe_title = re.sub(r'[\r\n"\\]+', "_", title)
    filename = f"{safe_title}.{_EXT[fmt]}"
    quoted = urllib.parse.quote(filename)
    return Response(
        content=content,
        media_type=_MIME[fmt],
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quoted}"},
    )
