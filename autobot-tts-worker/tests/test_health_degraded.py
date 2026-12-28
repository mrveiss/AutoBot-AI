# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for TTS worker /health degraded-engine reporting (issue #11718).

These run the worker's OWN ``_compute_degraded_state``, loaded from ``tts-worker.py.j2`` by
``testkit.tts_worker_template`` (#21363), without loading torch or pocket_tts.
"""

from typing import Optional

import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit


def _compute_degraded_state(hf_auth_ok: bool, hf_auth_error: Optional[str] = None) -> tuple[bool, Optional[str]]:
    worker = load_tts_worker_template({"_compute_degraded_state"})
    worker.update(_hf_auth_ok=hf_auth_ok, _hf_auth_error=hf_auth_error)
    return worker["_compute_degraded_state"]()


def test_a_working_login_is_not_degraded():
    assert _compute_degraded_state(hf_auth_ok=True) == (False, None)


def test_a_failed_login_is_degraded():
    degraded, reason = _compute_degraded_state(hf_auth_ok=False, hf_auth_error="401 Unauthorized")

    assert degraded is True
    assert "HuggingFace authentication failed" in reason


def test_a_changed_condition_makes_the_degraded_check_fail(monkeypatch):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit("if not _hf_auth_ok:", "if False:")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        test_a_failed_login_is_degraded()
