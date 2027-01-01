# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for cloud ASR provider adapters (Issue #10147).

All HTTP calls are mocked — no live API required.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voice_processing.providers import ProviderFailed, ProviderUnavailable
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider

_SA_JSON = '{"type": "service_account", "project_id": "p"}'  # pragma: allowlist secret

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def audio_file(tmp_path):
    """Create a tiny dummy audio file."""
    p = tmp_path / "test.wav"
    p.write_bytes(b"\x00" * 64)
    return str(p)


# ── CloudSpeechProvider base ─────────────────────────────────────────────────


def test_base_is_configured_false_when_no_key():
    p = DeepgramProvider()
    assert not p.is_configured


def test_base_is_configured_true_when_key_set(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "test-key")
    p = DeepgramProvider()
    assert p.is_configured


def test_cloud_provider_diarizes_flag(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "k")
    p = DeepgramProvider()
    assert p.diarizes is True


# ── Deepgram adapter ─────────────────────────────────────────────────────────


DEEPGRAM_RESPONSE = {
    "results": {
        "channels": [
            {
                "alternatives": [
                    {
                        "words": [
                            {"word": "Hello", "start": 0.1, "end": 0.5, "confidence": 0.98, "speaker": 0},
                            {"word": "world", "start": 0.6, "end": 1.0, "confidence": 0.95, "speaker": 1},
                        ]
                    }
                ]
            }
        ]
    }
}


@pytest.mark.asyncio
async def test_deepgram_transcribe_request_shape(audio_file, speech_vault):
    """Verify Deepgram sends correct params and auth header."""
    from autobot_shared.http_client import get_http_client

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=DEEPGRAM_RESPONSE)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    speech_vault("DEEPGRAM_API_KEY", "dg-key-123")
    provider = DeepgramProvider()

    manager = get_http_client()
    with patch.object(manager, "tracked_request", return_value=mock_resp) as mock_tracked_request:
        segments = await provider.transcribe(audio_file, "en")

    mock_tracked_request.assert_called_once()
    call_kwargs = mock_tracked_request.call_args
    assert call_kwargs.kwargs["headers"]["Authorization"] == "Bearer dg-key-123"
    assert call_kwargs.kwargs["params"]["diarize"] == "true"

    assert len(segments) == 2
    assert segments[0].speaker == "SPEAKER_00"
    assert segments[1].speaker == "SPEAKER_01"
    assert segments[0].text == "Hello"
    assert segments[0].start_time == pytest.approx(0.1)
    assert segments[0].end_time == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_deepgram_raises_on_api_error(audio_file, speech_vault):
    from autobot_shared.http_client import get_http_client

    mock_resp = AsyncMock()
    mock_resp.status = 401
    mock_resp.text = AsyncMock(return_value="unauthorized")
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    speech_vault("DEEPGRAM_API_KEY", "bad-key")
    provider = DeepgramProvider()

    manager = get_http_client()
    with patch.object(manager, "tracked_request", return_value=mock_resp):
        with pytest.raises(ProviderFailed):
            await provider.transcribe(audio_file, "en")


@pytest.mark.asyncio
async def test_deepgram_no_key_is_unavailable(audio_file):
    provider = DeepgramProvider()
    assert provider.is_available() is False
    with pytest.raises(ProviderUnavailable):
        await provider.transcribe(audio_file, "en")


# ── AssemblyAI adapter ────────────────────────────────────────────────────────


ASSEMBLYAI_COMPLETED = {
    "status": "completed",
    "utterances": [
        {"speaker": "A", "text": "Hello", "start": 0, "end": 500, "confidence": 0.9},
        {"speaker": "B", "text": "Hi", "start": 600, "end": 1000, "confidence": 0.85},
    ],
}


@pytest.mark.asyncio
async def test_assemblyai_transcribe_request_shape(audio_file, speech_vault):
    """Verify upload→submit→poll flow and speaker label mapping."""
    from autobot_shared.http_client import get_http_client

    upload_resp = AsyncMock()
    upload_resp.status = 200
    upload_resp.json = AsyncMock(return_value={"upload_url": "https://fake/audio"})
    upload_resp.__aenter__ = AsyncMock(return_value=upload_resp)
    upload_resp.__aexit__ = AsyncMock(return_value=False)

    submit_resp = AsyncMock()
    submit_resp.status = 200
    submit_resp.json = AsyncMock(return_value={"id": "txr123"})
    submit_resp.__aenter__ = AsyncMock(return_value=submit_resp)
    submit_resp.__aexit__ = AsyncMock(return_value=False)

    poll_resp = AsyncMock()
    poll_resp.status = 200
    poll_resp.json = AsyncMock(return_value=ASSEMBLYAI_COMPLETED)
    poll_resp.__aenter__ = AsyncMock(return_value=poll_resp)
    poll_resp.__aexit__ = AsyncMock(return_value=False)

    speech_vault("ASSEMBLYAI_API_KEY", "aai-key")
    provider = AssemblyAIProvider()

    manager = get_http_client()
    with patch.object(manager, "tracked_request", side_effect=[upload_resp, submit_resp, poll_resp]):
        with patch("voice_processing.providers.cloud.assemblyai_provider.asyncio.sleep", new=AsyncMock()):
            segments = await provider.transcribe(audio_file, "en")

    assert len(segments) == 2
    assert segments[0].speaker == "SPEAKER_A"
    assert segments[1].speaker == "SPEAKER_B"
    assert segments[0].start_time == pytest.approx(0.0)
    assert segments[0].end_time == pytest.approx(0.5)
    assert segments[0].text == "Hello"


@pytest.mark.asyncio
async def test_a_provider_that_detects_is_asked_to_when_no_language_is_named(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "k")
    speech_vault("ASSEMBLYAI_API_KEY", "k")
    answer = AsyncMock(status=200)
    answer.json = AsyncMock(return_value={"id": "t1"})
    answer.__aenter__ = AsyncMock(return_value=answer)
    answer.__aexit__ = AsyncMock(return_value=False)
    from autobot_shared.http_client import get_http_client

    with patch.object(get_http_client(), "tracked_request", return_value=answer) as sent:
        await DeepgramProvider()._call_api(b"audio", None, "k")
        await AssemblyAIProvider()._submit("https://fake/audio", None, "k")

    deepgram, assemblyai = sent.call_args_list
    assert deepgram.kwargs["params"]["detect_language"] == "true" and "language" not in deepgram.kwargs["params"]
    assert assemblyai.kwargs["json"]["language_detection"] is True and "language_code" not in assemblyai.kwargs["json"]


@pytest.mark.asyncio
async def test_assemblyai_no_key_is_unavailable(audio_file):
    provider = AssemblyAIProvider()
    with pytest.raises(ProviderUnavailable):
        await provider.transcribe(audio_file, "en")


# ── Google Cloud STT adapter ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_google_not_configured_when_lib_absent(audio_file, speech_vault):
    """When google-cloud-speech is not installed, is_configured=False."""
    import voice_processing.providers.cloud.google_provider as gmod

    original = gmod._google_available
    try:
        gmod._google_available = False
        speech_vault("GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON", _SA_JSON)
        provider = GoogleSpeechProvider()
        assert not provider.is_configured
        with pytest.raises(ProviderUnavailable):
            await provider.transcribe(audio_file, "en")
    finally:
        gmod._google_available = original


@pytest.mark.asyncio
async def test_google_not_configured_when_no_credentials():
    provider = GoogleSpeechProvider()
    assert not provider.is_configured


@pytest.mark.asyncio
async def test_google_transcribe_uses_diarization_config(audio_file, speech_vault, monkeypatch):
    """When lib + vaulted credentials present, verify diarization config is passed."""

    mock_word = MagicMock()
    mock_word.word = "Hello"
    mock_word.speaker_tag = 1
    mock_word.start_time.total_seconds.return_value = 0.0
    mock_word.end_time.total_seconds.return_value = 0.5
    mock_word.confidence = 0.95

    mock_alternative = MagicMock()
    mock_alternative.words = [mock_word]

    mock_result = MagicMock()
    mock_result.alternatives = [mock_alternative]

    mock_response = MagicMock()
    mock_response.results = [mock_result]

    mock_client = MagicMock()
    mock_client.recognize.return_value = mock_response

    import voice_processing.providers.cloud.google_provider as gmod

    monkeypatch.setattr("voice_processing.providers.selection._stored", lambda: "google")
    monkeypatch.setattr(gmod, "assert_egress_policy", AsyncMock())

    original = gmod._google_available
    try:
        gmod._google_available = True
        speech_vault("GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON", _SA_JSON)
        provider = GoogleSpeechProvider()

        with (
            patch("google.oauth2.service_account.Credentials.from_service_account_info") as from_info,
            patch("voice_processing.providers.cloud.google_provider._google_speech") as mock_speech,
        ):
            mock_speech.SpeechClient.return_value = mock_client
            from_info.return_value = "creds"
            mock_speech.RecognitionAudio = MagicMock(return_value=MagicMock())
            mock_speech.SpeakerDiarizationConfig = MagicMock(return_value=MagicMock())
            mock_speech.RecognitionConfig = MagicMock(return_value=MagicMock())
            mock_speech.RecognitionConfig.AudioEncoding = MagicMock()

            segments = await provider.transcribe(audio_file, "en")

        assert len(segments) == 1
        assert segments[0].speaker == "SPEAKER_01"
        assert segments[0].text == "Hello"
        # Verify diarization config was constructed
        mock_speech.SpeakerDiarizationConfig.assert_called_once()
        # the client is built from the vaulted JSON, no key file
        from_info.assert_called_once_with(json.loads(_SA_JSON))
        mock_speech.SpeechClient.assert_called_once_with(credentials="creds")
    finally:
        gmod._google_available = original


# ── Provider metadata ─────────────────────────────────────────────────────────


def test_provider_names(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "k")
    assert DeepgramProvider().provider_name == "Deepgram"
    speech_vault("ASSEMBLYAI_API_KEY", "k")
    assert AssemblyAIProvider().provider_name == "AssemblyAI"
    assert GoogleSpeechProvider().provider_name == "Google Cloud STT"


def test_supported_languages_non_empty(speech_vault):
    speech_vault("DEEPGRAM_API_KEY", "k")
    assert len(DeepgramProvider().supported_languages) > 0
    speech_vault("ASSEMBLYAI_API_KEY", "k")
    assert len(AssemblyAIProvider().supported_languages) > 0
    assert len(GoogleSpeechProvider().supported_languages) > 0


# ── rotation takes effect without a restart (#23409) ─────────────────────────


@pytest.mark.parametrize(
    "provider_cls, name",
    [
        (DeepgramProvider, "DEEPGRAM_API_KEY"),
        (AssemblyAIProvider, "ASSEMBLYAI_API_KEY"),
        (GoogleSpeechProvider, "GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON"),
    ],
)
def test_a_vault_rotation_reaches_the_provider_without_a_restart(provider_cls, name, speech_vault):
    provider = provider_cls()  # built once: the key is resolved per call, not at construction
    assert provider._resolve_key() is None
    speech_vault(name, "old-value")
    assert provider._resolve_key() == "old-value"  # pragma: allowlist secret
    speech_vault(name, "rotated-value")
    assert provider._resolve_key() == "rotated-value"  # pragma: allowlist secret


def test_assemblyai_keeps_the_word_times_of_an_utterance_and_invents_none():
    timed = [{"text": "Hello", "start": 100, "end": 450, "confidence": 0.9, "speaker": "A"}]
    utterances = [
        {"speaker": "A", "text": "Hello", "start": 100, "end": 450, "words": timed},
        {"speaker": "B", "text": "Hi", "start": 600, "end": 900, "words": [{"text": "Hi", "start": 600}]},
        {"speaker": "A", "text": "Yes", "start": 950, "end": 990},
    ]

    segments = AssemblyAIProvider()._parse({"utterances": utterances}, "en")

    assert [s.words for s in segments] == [[{"word": "Hello", "start": 0.1, "end": 0.45}], None, None]


# ── Service addresses (#23921) ────────────────────────────────────────────────

_ADDRESSES = [
    (DeepgramProvider, "DEEPGRAM_API_KEY", "AUTOBOT_DEEPGRAM_LISTEN_URL", "https://api.deepgram.com/v1/listen", ""),
    (
        AssemblyAIProvider,
        "ASSEMBLYAI_API_KEY",
        "AUTOBOT_ASSEMBLYAI_BASE_URL",
        "https://api.assemblyai.com/v2",
        "/upload",
    ),
]
_ADDRESS_IDS = ["deepgram", "assemblyai"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, key, setting, default, path", _ADDRESSES, ids=_ADDRESS_IDS)
@pytest.mark.parametrize("configured", [None, " ", "https://speech.example.com/v9"])
async def test_the_service_address_is_the_setting(
    provider, key, setting, default, path, configured, audio_file, speech_vault, monkeypatch
):
    from autobot_shared.http_client import get_http_client

    monkeypatch.delenv(setting, raising=False)
    if configured is not None:
        monkeypatch.setenv(setting, configured)
    speech_vault(key, "k")
    with patch.object(get_http_client(), "tracked_request", side_effect=RuntimeError("stop here")) as sent:
        with pytest.raises(ProviderFailed):
            await provider().transcribe(audio_file, "en")
    assert sent.call_args.args == ("POST", ((configured or "").strip() or default) + path)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, key, setting, default, path", _ADDRESSES, ids=_ADDRESS_IDS)
@pytest.mark.parametrize("refused", ["https://127.0.0.1/v2", "http://speech.example.com/v2"], ids=["private", "http"])
async def test_a_private_or_unencrypted_service_address_is_refused_before_anything_is_sent(
    provider, key, setting, default, path, refused, audio_file, speech_vault, monkeypatch
):
    from autobot_shared.http_client import get_http_client

    monkeypatch.setenv(setting, refused)
    speech_vault(key, "k")
    with patch.object(get_http_client(), "get_session", AsyncMock()) as session:
        with pytest.raises(ProviderFailed):
            await provider().transcribe(audio_file, "en")
    session.assert_not_called()
