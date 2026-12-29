# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for TTS worker /health degraded-engine reporting (issue #11718).

These run the worker's OWN ``_compute_degraded_state`` and ``_is_gated_model``, loaded from
``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363), without loading torch or pocket_tts. The worker's
module-level state (``_hf_auth_ok``, ``TTS_MODEL_ID`` ...) is set on the loaded namespace, which is what the
function reads.
"""

from typing import Optional

import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit


def _compute_degraded_state(
    tts_model_id: str,
    hf_auth_ok: bool = True,
    hf_auth_error: Optional[str] = None,
    voice_cloning_loaded: bool = True,
) -> tuple[bool, Optional[str]]:
    worker = load_tts_worker_template({"_compute_degraded_state"})
    worker.update(
        TTS_MODEL_ID=tts_model_id,
        _hf_auth_ok=hf_auth_ok,
        _hf_auth_error=hf_auth_error,
        _voice_cloning_loaded=voice_cloning_loaded,
    )
    return worker["_compute_degraded_state"]()


# ---------------------------------------------------------------------------
# Tests: healthy, non-degraded states
# ---------------------------------------------------------------------------


class TestNotDegraded:
    def test_public_model_hf_ok_not_degraded(self):
        state = dict(tts_model_id="facebook/mms-tts-eng", hf_auth_ok=True)
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is False
        assert reason is None

    def test_gated_model_voice_cloning_loaded_not_degraded(self):
        state = dict(
            tts_model_id="liquid-ai/kani-tts-2",
            hf_auth_ok=True,
            voice_cloning_loaded=True,
        )
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is False
        assert reason is None


# ---------------------------------------------------------------------------
# Tests: HF auth failure -> degraded
# ---------------------------------------------------------------------------


class TestDegradedOnAuthFailure:
    def test_auth_failed_is_degraded(self):
        state = dict(
            tts_model_id="liquid-ai/kani-tts-2",
            hf_auth_ok=False,
            hf_auth_error="Invalid user token",
        )
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is True
        assert "Invalid user token" in reason

    def test_auth_failed_reason_mentions_hf(self):
        state = dict(tts_model_id="mistralai/Mistral-7B-v0.1", hf_auth_ok=False, hf_auth_error="401")
        _, reason = _compute_degraded_state(**state)
        assert "HuggingFace authentication failed" in reason


# ---------------------------------------------------------------------------
# Tests: gated model fell back to public weights -> degraded
# ---------------------------------------------------------------------------


class TestDegradedOnVoiceCloningFallback:
    def test_gated_model_fallback_is_degraded(self):
        state = dict(
            tts_model_id="liquid-ai/kani-tts-2",
            hf_auth_ok=True,
            voice_cloning_loaded=False,
        )
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is True
        assert "liquid-ai/kani-tts-2" in reason
        assert "fell back" in reason

    def test_public_model_fallback_not_degraded(self):
        # has_voice_cloning False on a public (non-gated) model is not a
        # degraded state — gating never applied in the first place.
        state = dict(
            tts_model_id="facebook/mms-tts-eng",
            hf_auth_ok=True,
            voice_cloning_loaded=False,
        )
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is False
        assert reason is None


# ---------------------------------------------------------------------------
# Tests: auth failure takes precedence over voice-cloning check
# ---------------------------------------------------------------------------


class TestAuthFailurePrecedence:
    def test_auth_failure_reason_wins_over_fallback_reason(self):
        state = dict(
            tts_model_id="liquid-ai/kani-tts-2",
            hf_auth_ok=False,
            hf_auth_error="401 Unauthorized",
            voice_cloning_loaded=False,
        )
        degraded, reason = _compute_degraded_state(**state)
        assert degraded is True
        assert "HuggingFace authentication failed" in reason


def test_a_changed_gated_list_makes_the_gated_model_check_fail(monkeypatch):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit('    "liquid-ai/",\n', "")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        TestDegradedOnVoiceCloningFallback().test_gated_model_fallback_is_degraded()
