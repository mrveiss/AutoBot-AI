# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a recording has a picture, asked of the file the first time it is opened (#23668).

The container's name does not say: .webm and .mp4 are as often audio only. Rows that were never probed
hold NULL, and stay NULL while the file cannot be probed.
"""

import asyncio

from autobot_shared.env_registry import env
from media.audio.ffmpeg_service import get_ffmpeg_service
from transcriber.database import Database


async def with_video_probed(db: Database, recording: dict) -> dict:
    """*recording* with ``has_video`` filled in and stored, when it was still unknown and can be told in time."""
    if recording.get("has_video") is not None:
        return recording
    probe = get_ffmpeg_service().has_video_stream(recording["filepath"])
    try:
        found = await asyncio.wait_for(probe, env("AUTOBOT_TRANSCRIBER_VIDEO_PROBE_SECONDS"))
    except asyncio.TimeoutError:  # a request waits for this one: the picture is asked for again next time
        return recording
    if found is None:
        return recording
    try:
        await db.update_recording_fields(recording["id"], has_video=int(found))
    except KeyError:  # deleted while the file was probed: there is no row left to fill in
        return recording
    return {**recording, "has_video": int(found)}
