# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for HuggingFace token handling in the TTS worker (issue #3078).

These run the worker's OWN ``_configure_hf_token``, loaded from ``tts-worker.py.j2`` by
``testkit.tts_worker_template`` (#21363), without loading torch or pocket_tts.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit


def _configure_hf_token(hf_token: str | None, hub: MagicMock) -> dict:
    """Run the worker's ``_configure_hf_token`` with that token and hub; returns its namespace."""
    worker = load_tts_worker_template({"_configure_hf_token"})
    worker.update(HF_TOKEN=hf_token)
    with patch.dict("sys.modules", {"huggingface_hub": hub}):
        worker["_configure_hf_token"]()
    return worker


def test_a_token_logs_in_and_records_auth_ok(caplog):
    hub = MagicMock()
    with caplog.at_level(logging.INFO, logger="tts-worker"):
        worker = _configure_hf_token("hf_testtoken123", hub)

    hub.login.assert_called_once_with(token="hf_testtoken123", add_to_git_credential=False)
    assert worker["_hf_auth_ok"] is True
    assert "HuggingFace Hub authenticated" in caplog.text


def test_a_failed_login_is_recorded_and_its_text_only_logged(caplog):
    hub = MagicMock()
    hub.login.side_effect = RuntimeError("Invalid user token")

    with caplog.at_level(logging.ERROR, logger="tts-worker"):
        worker = _configure_hf_token("hf_bad", hub)

    assert worker["_hf_auth_ok"] is False
    assert "Invalid user token" in caplog.text
    assert "Invalid user token" not in str({k: v for k, v in worker.items() if k.startswith("_hf")})


@pytest.mark.parametrize("token", [None, ""], ids=["unset", "empty"])
def test_no_token_does_not_log_in_and_is_not_a_failure(token, caplog):
    hub = MagicMock()
    with caplog.at_level(logging.INFO, logger="tts-worker"):
        worker = _configure_hf_token(token, hub)

    hub.login.assert_not_called()
    assert worker["_hf_auth_ok"] is True
    assert "HF_TOKEN is not set" in caplog.text


def test_a_login_that_swallows_the_failure_makes_the_check_fail(monkeypatch, caplog):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit("            _hf_auth_ok = False\n", "            _hf_auth_ok = True\n")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        test_a_failed_login_is_recorded_and_its_text_only_logged(caplog)
