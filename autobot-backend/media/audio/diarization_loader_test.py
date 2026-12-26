# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The separation model loads only with the vault's token and verified files, and names each refusal (#23661)."""

import sys
import types
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from media.audio import diarization_loader as loader
from media.audio import diarization_service

REPO = "pyannote/speaker-diarization-community-1"
TOKEN = "vault-token"  # nosec B105  # a made-up value
_LOG_LEVELS = ("debug", "info", "warning", "error", "exception", "critical")


class _HubRefusal(Exception):
    def __init__(self, status: int):
        super().__init__(f"refused for {TOKEN}")
        self.response = SimpleNamespace(status_code=status)


@pytest.fixture()
def hub(monkeypatch):
    """The vault, the Hub and the library, each replaced; ``steps`` records the order they are used in."""
    from services import provider_key_vault

    fake = SimpleNamespace(
        steps=[], token=TOKEN, refusal=None, integrity=None, pipeline=object(), telemetry=[], logged=[]
    )

    def token(_name, _config):
        if isinstance(fake.token, Exception):
            raise fake.token
        return fake.token

    def download(_repo, filename, *, revision, token):
        if fake.refusal:
            raise fake.refusal
        fake.steps.append(("download", filename, revision, token))

    def verify(_repo):
        if fake.integrity:
            raise fake.integrity
        fake.steps.append(("verify",))

    def from_pretrained(_repo, *, revision, token):
        fake.steps.append(("load", revision, token))
        return fake.pipeline

    audio = types.ModuleType("pyannote.audio")
    audio.Pipeline = SimpleNamespace(from_pretrained=from_pretrained)
    telemetry = types.ModuleType("pyannote.audio.telemetry")
    telemetry.set_telemetry_metrics = fake.telemetry.append
    hub_module = types.ModuleType("huggingface_hub")
    hub_module.hf_hub_download = download
    monkeypatch.setitem(sys.modules, "pyannote", types.ModuleType("pyannote"))
    monkeypatch.setitem(sys.modules, "pyannote.audio", audio)
    monkeypatch.setitem(sys.modules, "pyannote.audio.telemetry", telemetry)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub_module)
    monkeypatch.setattr(provider_key_vault, "resolve_provider_key", token)
    monkeypatch.setattr(loader, "verify_cached_model", verify)

    def record(level):
        traceback = {"exc_info": True} if level == "exception" else {}  # logger.exception needs no keyword (#23779)
        return lambda *args, **kwargs: fake.logged.append((args, {**traceback, **kwargs}))

    recorder = SimpleNamespace(**{level: record(level) for level in _LOG_LEVELS})
    monkeypatch.setattr(loader, "logger", recorder)
    return fake


def _refused(hub, reason: str) -> loader.SeparationError:
    with pytest.raises(loader.SeparationError) as refused:
        loader.load_pipeline(REPO)
    assert refused.value.reason == reason
    assert TOKEN not in str(refused.value)
    for args, kwargs in hub.logged:
        assert TOKEN not in " ".join(map(str, args))
        assert not kwargs.get("exc_info")  # a traceback would carry the Hub's own text
    return refused.value


def test_the_pinned_files_are_fetched_and_verified_before_the_model_is_loaded(hub):
    revision = loader.get_pinned_revision(REPO)
    assert loader.load_pipeline(REPO) is hub.pipeline

    files = ("config.yaml", *loader.pinned_weight_files(REPO))
    downloads = [("download", name, revision, TOKEN) for name in files]
    assert hub.steps == [*downloads, ("verify",), ("load", revision, TOKEN)]
    assert hub.telemetry == [False]


def test_without_a_token_nothing_is_fetched(hub):
    hub.token = ""
    _refused(hub, loader.REASON_TOKEN_MISSING)
    assert hub.steps == []


def test_a_token_that_cannot_be_read_is_not_reported_as_missing(hub):
    from services.provider_key_vault import VaultKeyUnavailableError

    hub.token = VaultKeyUnavailableError("locked")
    _refused(hub, loader.REASON_TOKEN_UNREADABLE)
    assert hub.steps == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [(401, loader.REASON_TOKEN_REJECTED), (403, loader.REASON_LICENCE), (500, loader.REASON_ERROR)],
)
def test_the_hubs_refusal_is_named(hub, status, reason):
    hub.refusal = _HubRefusal(status)
    _refused(hub, reason)
    assert hub.steps == []
    assert hub.logged  # the refusal is logged, without the token


def test_files_that_fail_their_digest_are_never_loaded(hub):
    hub.integrity = loader.ModelIntegrityError("digest")
    _refused(hub, loader.REASON_INTEGRITY)
    assert not [step for step in hub.steps if step[0] == "load"]


def test_a_local_directory_with_the_models_name_is_refused(hub, monkeypatch, tmp_path):
    (tmp_path / REPO).mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    _refused(hub, loader.REASON_INTEGRITY)
    assert hub.steps == []


def test_a_library_that_returns_nothing_is_an_error(hub):
    hub.pipeline = None
    _refused(hub, loader.REASON_ERROR)


def _turns(*turns):
    tracks = [(SimpleNamespace(start=start, end=end), None, speaker) for start, end, speaker in turns]
    return SimpleNamespace(itertracks=lambda yield_label: tracks)


@pytest.mark.asyncio
async def test_a_version_4_result_gives_the_turns_and_the_exclusive_turns(monkeypatch, tmp_path):
    path = tmp_path / "meeting.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(np.array([[16384, -16384]] * 1600, dtype="<i2").tobytes())
    heard = []

    def pipeline(audio, **_kwargs):
        heard.append(audio)
        return SimpleNamespace(
            speaker_diarization=_turns((0.0, 3.0, "A"), (2.0, 4.0, "B")),
            exclusive_speaker_diarization=_turns((0.0, 2.0, "A"), (2.0, 4.0, "B")),
        )

    monkeypatch.setattr(diarization_service, "_pyannote_available", True)
    monkeypatch.setattr(diarization_service, "lazy_torch", lambda: SimpleNamespace(from_numpy=lambda array: array))
    service = diarization_service.DiarizationService()
    service._pipeline = pipeline
    turns = await service.diarize(str(path))

    assert [turn.to_tuple() for turn in turns] == [("A", 0.0, 3.0), ("B", 2.0, 4.0)]
    assert [turn.to_tuple() for turn in turns.exclusive] == [("A", 0.0, 2.0), ("B", 2.0, 4.0)]
    assert heard[0]["sample_rate"] == 16000 and heard[0]["waveform"].shape == (2, 1600)
    assert heard[0]["waveform"][0, 0] == 0.5 and heard[0]["waveform"][1, 0] == -0.5
