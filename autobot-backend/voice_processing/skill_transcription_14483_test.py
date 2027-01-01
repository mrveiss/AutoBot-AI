# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the voice transcription skill may read, and where its audio and text go (#14483).

The path validator, the audio upload gate and ``transcribe_file`` are the real ones. The recogniser's choice, the
local model, the permission check and the background run are stood in for.
"""

import asyncio
import io
import wave
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from skills.caller import calling_as, current_skill_caller
from voice_processing import skill_transcription

_HEARD = "the words that were said"
_USER = {"user_id": "u1", "username": "someone", "role": "admin"}


def _wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\0\0" * 1600)
    return buffer.getvalue()


@pytest.fixture()
def root(tmp_path: Path):
    """A file manager root with one recording, and one file beside it that is outside."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "a.wav").write_bytes(_wav())
    (tmp_path / "outside.wav").write_bytes(_wav())
    with patch("api.files.sandbox_root", return_value=shared):
        yield shared


@pytest.fixture()
def allowed():
    middleware = MagicMock(check_file_permissions=AsyncMock(return_value=(True, _USER)))
    with patch("auth_middleware.get_auth_middleware", return_value=middleware):
        yield middleware


@pytest.fixture()
def local_model(monkeypatch):
    """This server is the chosen recogniser; the model is a stand-in."""
    monkeypatch.setattr("voice_processing.providers.selection.recognition_choice", lambda: "local")
    model = MagicMock(return_value=_HEARD)
    monkeypatch.setattr("media.audio.pipeline._transcribe_file_blocking", model)
    return model


@pytest.fixture()
def background():
    """The background run takes nothing unless the test says so."""
    with patch("transcriber.handover.queue_if_long", AsyncMock(return_value=None)) as queue:
        yield queue


async def _ask(file_path: str, language: object = None) -> dict:
    with calling_as(MagicMock(), _USER):
        return await skill_transcription.transcribe_for_caller(file_path, language)


@pytest.mark.asyncio
async def test_a_clip_is_answered_with_its_text_in_the_callers_language(root, allowed, local_model, background):
    answer = await _ask("a.wav", "lv-LV")

    assert (answer["status"], answer["text"], answer["language"]) == ("complete", _HEARD, "lv")
    assert local_model.call_args.args[1] == "lv"
    assert allowed.check_file_permissions.await_args.args[1] == "download"


@pytest.mark.asyncio
async def test_an_absolute_path_and_a_link_inside_the_root_are_read(root, allowed, local_model, background):
    (root / "link.wav").symlink_to(root / "a.wav")

    assert (await _ask(str(root / "a.wav")))["text"] == _HEARD
    assert (await _ask("link.wav"))["text"] == _HEARD


@pytest.mark.asyncio
async def test_outside_missing_and_linked_out_answer_alike(root, allowed, local_model, background):
    (root / "away.wav").symlink_to(root.parent / "outside.wav")
    (root / "folder").mkdir()
    paths = ["../outside.wav", str(root.parent / "outside.wav"), "away.wav", "gone.wav", "folder", "%2e%2e/outside.wav"]

    answers = [await _ask(path) for path in paths]

    assert all(answer == answers[0] for answer in answers)
    assert answers[0]["code"] == "file_not_found"
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_without_a_caller_nothing_is_read(root, local_model):
    answer = await skill_transcription.transcribe_for_caller("a.wav")

    assert answer["code"] == "no_caller"
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_a_caller_who_may_not_download_is_refused(root, allowed, local_model):
    allowed.check_file_permissions.return_value = (False, _USER)

    assert (await _ask("a.wav"))["code"] == "not_permitted"
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_unconfigured_recognition_points_to_the_slm(root, allowed, local_model, monkeypatch):
    monkeypatch.setattr("voice_processing.providers.selection.recognition_choice", lambda: None)

    answer = await _ask("a.wav")

    assert answer["code"] == "not_configured" and "SLM" in answer["error"]
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_a_chosen_provider_gets_the_file_and_this_server_does_not(root, allowed, local_model, background):
    with (
        patch("voice_processing.by_choice.chosen_provider", AsyncMock(return_value="provider")),
        patch("voice_processing.by_choice.file_text", AsyncMock(return_value=_HEARD)),
    ):
        answer = await _ask("a.wav")

    assert answer["text"] == _HEARD
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_a_long_recording_becomes_the_background_recording(root, allowed, local_model, background):
    background.return_value = 7

    answer = await _ask("a.wav", "lv")

    assert (answer["status"], answer["recording_id"]) == ("queued", 7)
    assert answer["follow"]["transcript"] == "/api/transcriber/recordings/7/transcript"
    assert "text" not in answer
    assert background.await_args.args[1:] == (_USER, _wav(), "a.wav")
    assert background.await_args.kwargs == {"language": "lv"}
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_a_queue_that_is_down_says_the_recording_was_saved(root, allowed, local_model, background):
    detail = {"code": "queue_unavailable", "message": "Saved, not sent.", "recording_id": 7}
    background.side_effect = HTTPException(status_code=503, detail=detail)

    answer = await _ask("a.wav")

    assert (answer["success"], answer["code"], answer["recording_id"]) == (False, "queue_unavailable", 7)
    assert "7" in answer["error"]


@pytest.mark.asyncio
async def test_a_long_recording_without_a_store_is_not_transcribed_here(root, allowed, local_model, background):
    with patch("media.audio.long_upload.is_long_upload", AsyncMock(return_value=True)):
        answer = await _ask("a.wav")

    assert answer["code"] == "no_background_store"
    local_model.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, content, code",
    [
        ("a.txt", b"words", "unsupported_type"),
        ("b.wav", b"not audio at all", "not_audio"),
        ("c.wav", b"", "empty_file"),
    ],
)
async def test_the_audio_upload_gate_applies(root, allowed, local_model, name, content, code):
    await asyncio.to_thread((root / name).write_bytes, content)

    assert (await _ask(name))["code"] == code
    local_model.assert_not_called()


@pytest.mark.asyncio
async def test_the_upload_byte_cap_applies(root, allowed, local_model):
    with patch("media.audio.upload_limits.max_upload_bytes", return_value=10):
        assert (await _ask("a.wav"))["code"] == "too_large"


@pytest.mark.asyncio
async def test_a_language_that_is_no_code_is_refused(root, allowed, local_model):
    assert (await _ask("a.wav", "../en"))["code"] == "language_not_understood"


@pytest.mark.asyncio
async def test_no_recognised_text_reaches_this_modules_log(root, allowed, local_model, background):
    with patch.object(skill_transcription, "logger") as log:
        await _ask("a.wav")
        await _ask("gone.wav")

    assert _HEARD not in str(log.mock_calls)


@pytest.mark.asyncio
async def test_an_opened_file_is_audited_with_the_user_and_path_and_no_words(root, allowed, local_model, background):
    request = MagicMock()
    with calling_as(request, _USER):
        await skill_transcription.transcribe_for_caller("a.wav")
        await skill_transcription.transcribe_for_caller("gone.wav")

    audit = request.app.state.security_layer.audit_log
    audit.assert_called_once()
    assert audit.call_args.args[:3] == ("file.transcribe", "someone", "success")
    assert audit.call_args.args[3]["path"] == "a.wav"
    assert _HEARD not in str(audit.call_args)


@pytest.mark.asyncio
async def test_the_execute_route_says_who_is_calling():
    from api.schemas_code import SkillExecuteResponse
    from api.skills import execute_skill

    seen = []

    async def run(*_args):
        seen.append(current_skill_caller())
        return {"success": True}

    request, body = MagicMock(), MagicMock(action="transcribe_audio", params={})
    with patch("api.skills._get_manager", return_value=MagicMock(execute_skill=run)):
        result = await execute_skill("voice-transcription", body, request, _USER, None)

    assert SkillExecuteResponse(**result).success
    assert (seen[0].request, seen[0].user) == (request, _USER)
    assert current_skill_caller() is None
