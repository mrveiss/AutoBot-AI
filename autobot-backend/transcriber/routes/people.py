# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Project speakers and the links to them (#23669)."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from transcriber.database import Database
from transcriber.deps import authenticate, caller_can_access, get_transcriber_db_from_request
from transcriber.models import (
    ProjectSpeakerOut,
    ProjectSpeakerRename,
    ProjectSpeakersAdd,
    SpeakerLink,
    SpeakerOut,
    SpeakerSuggestion,
)
from transcriber.name_suggestions import suggest
from transcriber.routes.transcripts import (
    _require_editable,
    _require_recording_owner,
    correction_refusals,
    present_recording,
    present_row,
)

router = APIRouter(tags=["transcriber-people"], dependencies=[Depends(authenticate)])


async def _require_project(project_id: int, request: Request, db: Database) -> None:
    project = await db.get_project(project_id)
    if not project or not caller_can_access(project, request):
        raise HTTPException(404, "Project not found")


async def _owned_person(person_id: int, request: Request, db: Database) -> dict:
    person = await db.get_project_speaker(person_id)
    if not person:
        raise HTTPException(404, "Project speaker not found")
    await _require_project(person["project_id"], request, db)
    return person


async def _listed(project_id: int, db: Database) -> list[ProjectSpeakerOut]:
    return [ProjectSpeakerOut(**p) for p in await db.list_project_speakers(project_id)]


@router.get("/projects/{project_id}/speakers", response_model=list[ProjectSpeakerOut])
async def list_people(project_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    await _require_project(project_id, request, db)
    return await _listed(project_id, db)


@router.post("/projects/{project_id}/speakers", response_model=list[ProjectSpeakerOut], status_code=201)
async def add_people(
    project_id: int,
    body: ProjectSpeakersAdd,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    await _require_project(project_id, request, db)
    await db.add_project_speakers(project_id, body.names)
    return await _listed(project_id, db)


@router.patch("/project-speakers/{person_id}", response_model=ProjectSpeakerOut)
async def rename_person(
    person_id: int,
    body: ProjectSpeakerRename,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    await _owned_person(person_id, request, db)
    with correction_refusals():
        await db.rename_project_speaker(person_id, body.name)
    return present_row(ProjectSpeakerOut, await db.get_project_speaker(person_id))


@router.delete("/project-speakers/{person_id}", status_code=204)
async def remove_person(person_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    await _owned_person(person_id, request, db)
    await db.remove_project_speaker(person_id)
    return Response(status_code=204)


@router.put("/speakers/{speaker_id}/link", response_model=SpeakerOut)
async def link_speaker(
    speaker_id: int, body: SpeakerLink, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    speaker = await db.get_speaker(speaker_id)
    if not speaker:
        raise HTTPException(404, "Speaker not found")
    await _require_recording_owner(speaker["recording_id"], request, db)
    await _require_editable(speaker["recording_id"], db, speaker)
    if body.project_speaker_id is None:
        with correction_refusals():
            await db.unlink_speaker(speaker_id)
        return present_row(SpeakerOut, await db.get_speaker(speaker_id))
    person = await _owned_person(body.project_speaker_id, request, db)
    recording = await present_recording(speaker["recording_id"], db)
    if person["project_id"] != recording["project_id"]:
        raise HTTPException(400, "That speaker belongs to another project")
    with correction_refusals():
        await db.link_speaker(speaker_id, person["id"], only_unnamed=body.from_suggestion)
    return present_row(SpeakerOut, await db.get_speaker(speaker_id))


@router.get("/recordings/{recording_id}/speaker-suggestions", response_model=list[SpeakerSuggestion])
async def speaker_suggestions(
    recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    await _require_recording_owner(recording_id, request, db)
    recording = await present_recording(recording_id, db)
    found = await asyncio.to_thread(  # CPU-bound over every segment: off the event loop
        suggest,
        await db.list_segments(recording_id),
        await db.list_project_speakers(recording["project_id"]),
        await db.list_speakers(recording_id),
        recording.get("language_detected"),
    )
    return [SpeakerSuggestion(**item) for item in found]
