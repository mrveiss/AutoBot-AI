# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/models.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pydantic request/response schemas and status enum for the transcriber module."""

import json
from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from transcriber.corrections import MAX_SEGMENT_CHARS

#: A name to show: a blank one is refused, since it would leave a speaker without any.
ShownName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class RecordingStatus(str, Enum):
    """Canonical recording lifecycle states.

    Values match the DB default ('pending'), the RecordingOut schema Literal,
    and the frontend type — do not change string values.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETE = "complete"
    ERROR = "error"


class TranscriberProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)


class TranscriberProjectUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str
    created_at: datetime
    user_id: str


class RecordingCreate(BaseModel):
    project_id: int = Field(gt=0, description="Project ID to associate with this recording")


class RecordingOut(BaseModel):
    id: int
    project_id: int
    filename: str
    duration: float | None
    status: Literal["pending", "processing", "complete", "error"]
    speaker_count: int
    process_seconds: float | None
    engine_used: str | None
    language_detected: str | None
    uploaded_at: datetime
    failure_stage: str | None
    failure_reason: str | None
    separation_status: Literal["ran", "unavailable", "failed", "provider"] | None = None
    separation_reason: str | None = None
    expected_speakers: int | None = None
    failed_turns: int = 0
    noise_turns: int = 0
    #: More than one: the shown transcript's speakers were separated in parts (#23944).
    separation_windows: int | None = None
    #: The number of speakers asked for, when fewer were found.
    separation_requested_speakers: int | None = None
    speech_model: str | None = None
    speech_model_revision: str | None = None
    speech_model_note: str | None = None
    #: ``[start, end, code]`` of each turn of the shown run that was not recognised (#24187).
    unrecognised_turns: list[tuple[float, float, str]] = []
    has_transcript: bool = False
    has_video: bool = False

    @field_validator("unrecognised_turns", mode="before")
    @classmethod
    def _stored_as_text(cls, value: object) -> object:
        return json.loads(value) if isinstance(value, str) else value or []

    @field_validator("has_video", mode="before")
    @classmethod
    def _not_probed_yet(cls, value: object) -> object:
        return False if value is None else value


class RerunRequest(BaseModel):
    """Options for running a recording again (#23666)."""

    expected_speakers: int | None = Field(default=None, ge=1, le=50)
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")
    confirm: bool = False  # required when the current transcript holds corrections or notes


class TranscriptVersionOut(BaseModel):
    version: int
    created_at: datetime
    engine_used: str | None
    is_current: bool


class SpeakerOut(BaseModel):
    id: int
    recording_id: int
    label: str
    display_name: str
    language: str | None
    project_speaker_id: int | None = None


class SpeakerUpdate(BaseModel):
    display_name: ShownName


class SpeakerMerge(BaseModel):
    source_speaker_id: int = Field(gt=0, description="Speaker ID to merge from (will be deleted)")
    target_speaker_id: int = Field(gt=0, description="Speaker ID to merge into (will remain)")


#: The most speakers a user may ask separation to find.
MAX_EXPECTED_SPEAKERS = 50


class WordOut(BaseModel):
    word: str
    start: float
    end: float


class ProjectSpeakerOut(BaseModel):
    id: int
    project_id: int
    name: str
    is_placeholder: bool


class ProjectSpeakersAdd(BaseModel):
    names: list[Annotated[str, Field(max_length=100)]] = Field(min_length=1, max_length=500)


class ProjectSpeakerRename(BaseModel):
    name: ShownName


class SpeakerLink(BaseModel):
    project_speaker_id: int | None = Field(gt=0)  # required: null unlinks
    from_suggestion: bool = False  # refused if the user has already named this speaker (#23672)


class SuggestionTurn(BaseModel):
    segment_id: int
    start_time: float
    text: str
    next_segment_id: int
    next_start_time: float


class SpeakerSuggestion(BaseModel):
    speaker_id: int
    project_speaker_id: int
    name: str
    confidence: float
    shared_with: list[int]  # other speakers offered the same person
    turns: list[SuggestionTurn]


class SegmentOut(BaseModel):
    id: int
    recording_id: int
    speaker_id: int | None
    start_time: float
    end_time: float
    text: str
    original_text: str
    is_edited: bool
    is_overlap: bool
    words: list[WordOut] | None = None


class SegmentUpdate(BaseModel):
    text: str = Field(min_length=0, max_length=MAX_SEGMENT_CHARS)
    expected_text: str  # the text the edit was made from; a different stored text is refused


class SegmentSpeaker(BaseModel):
    speaker_id: int = Field(gt=0)


class SegmentSplit(BaseModel):
    position: int = Field(gt=0, description="Character position in the segment's text to split before")
    expected_text: str  # the text the position was counted in


class SegmentJoin(BaseModel):
    segment_ids: list[int] = Field(min_length=2, max_length=2)


class NoteCreate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class NoteUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class NoteOut(BaseModel):
    id: int
    segment_id: int
    recording_id: int
    content: str
    created_at: datetime


class TranscriptOut(BaseModel):
    recording: RecordingOut
    speakers: list[SpeakerOut]
    segments: list[SegmentOut]


class TranscriberExportRequest(BaseModel):
    format: Literal["docx", "pdf", "srt", "vtt"]
    include_timestamps: bool = True
    include_notes: bool = True
    include_speaker_names: bool = True
    #: A stored analysis to put into a DOCX or PDF, with the transcript or on its own (#23676).
    summary: Literal["summarize", "key_facts", "protocol"] | None = None
    include_transcript: bool = True


class AiAskRequest(BaseModel):
    action: Literal["summarize", "key_facts", "protocol", "custom"]
    custom_question: str | None = None
    #: Answer language; the meeting's main language when not given.
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")


class KbPushRequest(BaseModel):
    #: The collection to join; left out, the transcript joins none.
    collection_id: str | None = Field(default=None, min_length=1, max_length=200)


class KbCollectionOutcome(BaseModel):
    """What happened to the segments that were to join the named collection."""

    added: int
    already_present: int
    missing: int


class KbPushOutcome(BaseModel):
    """The answer of one push to the Knowledge Base, counted segment by segment."""

    status: Literal["ok", "partial", "failed"]
    segments: int
    indexed: int
    duplicate: int
    failed: int
    collection: KbCollectionOutcome


class KbPushStatus(BaseModel):
    pushed: bool
    pushed_at: datetime | None
    kb_collection_id: str | None
    pushed_by: str | None
