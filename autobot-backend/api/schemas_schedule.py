# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ScheduleSpec contract and the preview bodies (#18432); the rules are in ``autobot_shared.schedule_spec``."""

from typing import Annotated, List, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

_ZONE_MAX = 64
_RULE_MAX = 200
PREVIEW_MAX_RUNS = 10


class _SpecBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(min_length=1, max_length=_ZONE_MAX)


class CronSpec(_SpecBase):
    kind: Literal["cron"]
    cron: str = Field(min_length=1, max_length=_RULE_MAX)


class CalendarSpec(_SpecBase):
    kind: Literal["calendar"]
    rrule: str = Field(min_length=1, max_length=_RULE_MAX)


class OnceSpec(_SpecBase):
    kind: Literal["once"]
    at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


ScheduleSpec = Annotated[Union[CronSpec, CalendarSpec, OnceSpec], Field(discriminator="kind")]


class SchedulePreviewRequest(BaseModel):
    spec: ScheduleSpec
    count: int = Field(3, ge=1, le=PREVIEW_MAX_RUNS)


class SchedulePreviewResponse(BaseModel):
    valid: bool = True
    kind: Literal["cron", "calendar", "once"]
    #: ISO-8601 with the offset of the spec's zone.
    next_runs: List[str]
