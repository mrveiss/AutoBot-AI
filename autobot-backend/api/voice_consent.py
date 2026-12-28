# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cloned voice needs the speaker's consent on record (#23316).

Cloning a voice, as a stored profile (``/voice/voices/create``) or for one synthesis (``/voice/clone-voice``),
takes an attestation: either that the caller is cloning their own voice, or the name of the speaker who agreed.
Who attested and when come from the session and the server clock, never from the request. A profile stores the
record with the voice; a voice that predates the record is listed with ``consent: null`` ("consent not recorded"),
never deleted.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timezone

from fastapi import HTTPException, UploadFile

from api.voice_bundle_helpers import voice_bundle_user_id

#: The code a clone without an attestation is refused with.
VOICE_CONSENT_REQUIRED_CODE = "voice.consent_required"
#: The longest speaker name kept; a name is a label for a person, not free text.
CONSENT_SPEAKER_MAX_CHARS = 200


def _names_someone(speaker: str) -> bool:
    """Whether *speaker* has a visible character: zero-width and other format characters (Unicode ``Cf``) alone do not.

    They are only discounted, never stripped: ZWNJ joins letters in a Persian name, so it stays in the stored name.
    """
    return any(unicodedata.category(ch) != "Cf" for ch in speaker)


def voice_consent(current_user: dict, consent_self: bool, consent_speaker: str) -> dict:
    """The consent record for a clone, or a 400 ``voice.consent_required`` when the request attests none."""
    speaker = " ".join(consent_speaker.split())[:CONSENT_SPEAKER_MAX_CHARS]
    if not consent_self and not _names_someone(speaker):
        raise HTTPException(
            status_code=400,
            detail={
                "code": VOICE_CONSENT_REQUIRED_CODE,
                "message": "Cloning a voice needs the speaker's consent: confirm it is your own voice, "
                "or name the speaker who agreed.",
            },
        )
    return {
        "self_clone": bool(consent_self),
        "speaker": None if consent_self else speaker,
        "attested_by": voice_bundle_user_id(current_user),
        "attested_at": datetime.now(timezone.utc).isoformat(),
    }


async def attested_reference(upload: UploadFile, user: dict, consent_self: bool, speaker: str) -> tuple[bytes, dict]:
    """A clone's reference as WAV (#18477) and its consent record (#23316), in the order the checks must run.

    The size and type gate comes first, so an oversized or mistyped upload is a 413/415 before any work; then the
    consent (400); only then the conversion, so an unattested clone is never decoded.
    """
    # Function-local: the media package import chain is not inert (see api/voice.py _whisper_sync).
    from media.audio.reference_wav import UNSUPPORTED_AUDIO_CODE, to_reference_wav  # noqa: PLC0415
    from media.audio.upload_limits import read_capped_audio  # noqa: PLC0415

    raw = await read_capped_audio(upload, content_code=UNSUPPORTED_AUDIO_CODE)
    consent = voice_consent(user, consent_self, speaker)
    return await to_reference_wav(raw, upload.filename), consent
