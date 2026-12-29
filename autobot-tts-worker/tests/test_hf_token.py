# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for HuggingFace token handling in the TTS worker (issue #3078).

These run the worker's OWN ``_is_gated_model``, ``_warn_missing_token`` and ``_configure_hf_token``, loaded
from ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363), without loading torch or pocket_tts. The module
state the worker reads (``HF_TOKEN``, ``TTS_MODEL_ID``) is set on the loaded namespace.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit


def _is_gated_model(model_id: str) -> bool:
    return load_tts_worker_template({"_is_gated_model"})["_is_gated_model"](model_id)


def _configure_hf_token(hf_token: str | None, model_id: str) -> dict:
    """Run the worker's ``_configure_hf_token`` with that token and model; returns its namespace."""
    worker = load_tts_worker_template({"_configure_hf_token"})
    worker.update(HF_TOKEN=hf_token, TTS_MODEL_ID=model_id)
    worker["_configure_hf_token"]()
    return worker


# ---------------------------------------------------------------------------
# Tests: _is_gated_model
# ---------------------------------------------------------------------------


class TestIsGatedModel:
    def test_liquid_ai_is_gated(self):
        assert _is_gated_model("liquid-ai/kani-tts-2") is True

    def test_meta_llama_is_gated(self):
        assert _is_gated_model("meta-llama/Llama-3-8B") is True

    def test_mistralai_is_gated(self):
        assert _is_gated_model("mistralai/Mistral-7B-v0.1") is True

    def test_stabilityai_is_gated(self):
        assert _is_gated_model("stabilityai/stable-diffusion-xl-base-1.0") is True

    def test_public_model_not_gated(self):
        assert _is_gated_model("facebook/mms-tts-eng") is False

    def test_empty_string_not_gated(self):
        assert _is_gated_model("") is False

    def test_partial_prefix_not_gated(self):
        # "liquid-ai" without trailing slash should not match
        assert _is_gated_model("liquid-ai-clone/other-model") is False


# ---------------------------------------------------------------------------
# Tests: _configure_hf_token — token present
# ---------------------------------------------------------------------------


class TestConfigureHfTokenPresent:
    def test_calls_hub_login_with_token(self):
        mock_hub = MagicMock()
        with patch.dict("sys.modules", {"huggingface_hub": mock_hub}):
            _configure_hf_token("hf_testtoken123", "liquid-ai/kani-tts-2")
        mock_hub.login.assert_called_once_with(token="hf_testtoken123", add_to_git_credential=False)

    def test_logs_authenticated_message(self, caplog):
        mock_hub = MagicMock()
        with patch.dict("sys.modules", {"huggingface_hub": mock_hub}):
            with caplog.at_level(logging.INFO, logger="tts-worker"):
                _configure_hf_token("hf_testtoken123", "liquid-ai/kani-tts-2")
        assert "HuggingFace Hub authenticated" in caplog.text

    def test_does_not_warn_when_token_set(self, caplog):
        mock_hub = MagicMock()
        with patch.dict("sys.modules", {"huggingface_hub": mock_hub}):
            with caplog.at_level(logging.WARNING, logger="tts-worker"):
                _configure_hf_token("hf_testtoken123", "liquid-ai/kani-tts-2")
        assert "HF_TOKEN is not set" not in caplog.text


# ---------------------------------------------------------------------------
# Tests: _configure_hf_token — token absent, gated model
# ---------------------------------------------------------------------------


class TestConfigureHfTokenAbsentGated:
    def test_logs_warning_for_gated_model(self, caplog):
        with caplog.at_level(logging.WARNING, logger="tts-worker"):
            _configure_hf_token(None, "liquid-ai/kani-tts-2")
        assert "HF_TOKEN is not set" in caplog.text
        assert "gated" in caplog.text
        assert "liquid-ai/kani-tts-2" in caplog.text

    def test_warning_mentions_vault_hf_token(self, caplog):
        with caplog.at_level(logging.WARNING, logger="tts-worker"):
            _configure_hf_token(None, "meta-llama/Llama-3-8B")
        assert "vault_hf_token" in caplog.text

    def test_warning_mentions_401_403(self, caplog):
        with caplog.at_level(logging.WARNING, logger="tts-worker"):
            _configure_hf_token(None, "mistralai/Mistral-7B-v0.1")
        assert "401/403" in caplog.text

    def test_does_not_call_hub_login_when_no_token(self):
        mock_hub = MagicMock()
        with patch.dict("sys.modules", {"huggingface_hub": mock_hub}):
            _configure_hf_token(None, "liquid-ai/kani-tts-2")
        mock_hub.login.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: _configure_hf_token — token absent, public model
# ---------------------------------------------------------------------------


class TestConfigureHfTokenAbsentPublic:
    def test_logs_info_not_warning_for_public_model(self, caplog):
        with caplog.at_level(logging.DEBUG, logger="tts-worker"):
            _configure_hf_token(None, "facebook/mms-tts-eng")
        # Should log at INFO, not WARNING
        warning_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert not warning_records

    def test_info_message_says_fine_for_public(self, caplog):
        with caplog.at_level(logging.INFO, logger="tts-worker"):
            _configure_hf_token(None, "facebook/mms-tts-eng")
        assert "fine for public models" in caplog.text


# ---------------------------------------------------------------------------
# Tests: empty string token treated as absent
# ---------------------------------------------------------------------------


class TestEmptyTokenTreatedAsAbsent:
    def test_empty_string_triggers_warning_for_gated_model(self, caplog):
        # os.getenv returns '' when var is set but empty; falsy check must catch it
        with caplog.at_level(logging.WARNING, logger="tts-worker"):
            _configure_hf_token("", "liquid-ai/kani-tts-2")
        assert "HF_TOKEN is not set" in caplog.text

    def test_empty_string_does_not_call_login(self):
        mock_hub = MagicMock()
        with patch.dict("sys.modules", {"huggingface_hub": mock_hub}):
            _configure_hf_token("", "liquid-ai/kani-tts-2")
        mock_hub.login.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: the auth state the worker records for /health (#11718), only visible on the real code
# ---------------------------------------------------------------------------


class TestRecordedAuthState:
    def test_a_successful_login_records_auth_ok(self):
        with patch.dict("sys.modules", {"huggingface_hub": MagicMock()}):
            worker = _configure_hf_token("hf_testtoken123", "liquid-ai/kani-tts-2")
        assert (worker["_hf_auth_ok"], worker["_hf_auth_error"]) == (True, None)

    def test_a_failed_login_records_the_reason(self):
        hub = MagicMock()
        hub.login.side_effect = RuntimeError("Invalid user token")
        with patch.dict("sys.modules", {"huggingface_hub": hub}):
            worker = _configure_hf_token("hf_bad", "liquid-ai/kani-tts-2")
        assert worker["_hf_auth_ok"] is False
        assert "Invalid user token" in worker["_hf_auth_error"]

    def test_no_token_for_a_gated_model_records_a_failure(self):
        worker = _configure_hf_token(None, "liquid-ai/kani-tts-2")
        assert worker["_hf_auth_ok"] is False and "gated" in worker["_hf_auth_error"]

    def test_contrast_no_token_for_a_public_model_stays_ok(self):
        worker = _configure_hf_token(None, "facebook/mms-tts-eng")
        assert (worker["_hf_auth_ok"], worker["_hf_auth_error"]) == (True, None)


def test_a_changed_gated_list_makes_the_gated_model_check_fail(monkeypatch):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit('    "liquid-ai/",\n', "")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        TestIsGatedModel().test_liquid_ai_is_gated()
