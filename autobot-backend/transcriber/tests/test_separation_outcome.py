# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording says whether speaker separation ran, and the loader names what to do (#23661)."""

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from media.audio import diarization_loader as loader
from media.audio.diarization_loader import SeparationError
from transcriber.draft import run_separation, separation_left_behind
from transcriber.orchestrator import TranscriberOrchestrator
from voice_processing.providers import TranscriptSegment

REPO = "pyannote/speaker-diarization-community-1"


def _service(**kwargs):
    return SimpleNamespace(diarize=AsyncMock(**kwargs))


@pytest.mark.asyncio
async def test_missing_library_is_recorded_as_unavailable():
    service = _service(side_effect=SeparationError(loader.REASON_LIBRARY_MISSING, "not installed"))
    result = await run_separation(service, "a.wav")
    assert (result.status, result.reason, result.turns) == ("unavailable", "library_missing", [])


@pytest.mark.asyncio
async def test_a_raised_exception_is_recorded_as_failed():
    result = await run_separation(_service(side_effect=RuntimeError("boom")), "a.wav")
    assert (result.status, result.reason, result.turns) == ("failed", "error", [])


@pytest.mark.asyncio
async def test_a_separator_that_never_returns_ends_as_failed(monkeypatch):
    monkeypatch.setattr("transcriber.draft.inference_budget_seconds", lambda _seconds: 0.05)
    monkeypatch.setattr("transcriber.draft._separation_left_behind", False)

    async def never(*_args, **_kwargs):
        await asyncio.Event().wait()

    result = await asyncio.wait_for(run_separation(SimpleNamespace(diarize=never), "a.wav"), timeout=5)
    assert (result.status, result.reason) == ("failed", "error")
    assert separation_left_behind()  # so the worker process is replaced after this run

    said = TranscriptSegment(text="all of it", start_time=0.0, end_time=1.0, confidence=1.0)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    whole = AsyncMock(return_value=SimpleNamespace(provider=None, segments=[said]))
    orchestrator.provider_registry = SimpleNamespace(
        transcribe_with_fallback=whole, external_provider_chosen=lambda: False
    )
    monkeypatch.setattr(orchestrator, "_provider_separates", AsyncMock(return_value=False))
    monkeypatch.setattr(orchestrator, "_diarize", AsyncMock(return_value=result))
    draft = await orchestrator._build_draft({"id": 1}, "a.wav", "auto", None)
    assert [s.text for s in draft.segments] == ["all of it"]  # complete, and stored as not separated
    assert (draft.separation.status, draft.separation.reason) == ("failed", "error")


@pytest.mark.asyncio
async def test_expected_speakers_reach_diarize():
    service = _service(return_value=[])
    await run_separation(service, "a.wav", expected_speakers=3)
    service.diarize.assert_awaited_once_with("a.wav", min_speakers=3, max_speakers=3)


def _vault(value):
    return patch("services.provider_key_vault.resolve_provider_key", return_value=value)


def test_token_is_asked_of_the_secrets_manager_with_no_environment_fallback(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "from-the-environment")
    with _vault("") as resolve, pytest.raises(SeparationError) as caught:
        loader.load_pipeline(REPO)
    resolve.assert_called_once_with("HF_TOKEN", "")
    assert caught.value.reason == "token_missing"
    assert "Secrets page" in str(caught.value)


@pytest.mark.parametrize(("status", "reason"), [(401, "token_rejected"), (403, "licence_not_accepted")])
def test_a_refusal_names_the_step_and_never_the_token(status, reason, caplog):
    token = "hf_made_up_value_for_this_test"  # pragma: allowlist secret
    refusal = RuntimeError(f"refused {token}")
    refusal.response = MagicMock(status_code=status)
    with _vault(token), patch.object(loader, "_fetch_files", side_effect=refusal):
        with pytest.raises(SeparationError) as caught:
            loader.load_pipeline(REPO)
    assert caught.value.reason == reason
    assert token not in str(caught.value)
    assert token not in caplog.text


def test_every_install_path_adds_the_media_libraries_as_its_own_step(tmp_path):
    """Separation is absent unless each path installs them, and a failure must not stop the update (#23661)."""
    root = Path(__file__).resolve().parents[3]
    script = root / "scripts" / "build-filtered-requirements.sh"
    manifest = root / "autobot-backend" / "requirements.txt"
    built = subprocess.run(
        ["bash", str(script), str(manifest), str(root), str(tmp_path)], capture_output=True, text=True, check=True
    )
    directives = [line.partition("#")[0] for line in built.stdout.splitlines()]
    assert not [
        line for line in directives if "requirements-media.txt" in line
    ], "the required install must not depend on the media one"
    for installer in (
        "autobot-slm-backend/ansible/playbooks/update-all-nodes.yml",
        "autobot-slm-backend/ansible/roles/backend/tasks/main.yml",
        "autobot-slm-backend/api/venv_reconcile.py",
        "autobot-slm-backend/services/deploy_artifacts.py",
        "autobot-infrastructure/shared/scripts/install-bare-metal.sh",
        "docker/backend/Dockerfile",
    ):
        assert "requirements-media.txt" in (root / installer).read_text(encoding="utf-8"), installer


def test_transformers_is_a_required_dependency_of_the_backend():
    backend = Path(__file__).resolve().parents[2]
    required = (backend / "requirements.txt").read_text(encoding="utf-8").splitlines()
    optional = (backend / "requirements-media.txt").read_text(encoding="utf-8").splitlines()
    assert [line for line in required if line.startswith("transformers")]
    assert not [line for line in optional if line.startswith("transformers")]
