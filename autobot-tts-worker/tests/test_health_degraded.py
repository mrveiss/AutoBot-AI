# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for TTS worker /health degraded-engine reporting (issue #11718).

These run the worker's OWN ``_compute_degraded_state``, loaded from ``tts-worker.py.j2`` by
``testkit.tts_worker_template`` (#21363), without loading torch or pocket_tts.
"""

import sys
import types
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit, render_template


def _compute_degraded_state(hf_auth_ok: bool) -> tuple[bool, Optional[str]]:
    worker = load_tts_worker_template({"_compute_degraded_state"})
    worker.update(_hf_auth_ok=hf_auth_ok)
    return worker["_compute_degraded_state"]()


def test_a_working_login_is_not_degraded():
    assert _compute_degraded_state(hf_auth_ok=True) == (False, None)


def test_a_failed_login_is_degraded():
    degraded, reason = _compute_degraded_state(hf_auth_ok=False)

    assert degraded is True
    assert "HuggingFace authentication failed" in reason


def test_a_changed_condition_makes_the_degraded_check_fail(monkeypatch):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit("if not _hf_auth_ok:", "if False:")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        test_a_failed_login_is_degraded()


def test_a_model_that_cannot_load_is_reported_by_the_error_s_type_alone(tmp_path):
    worker = load_tts_worker_template({"_load_model"})
    worker.update(MODELS_DIR=tmp_path, VOICES_DIR=tmp_path / "voices", HF_TOKEN=None)
    load = MagicMock(side_effect=RuntimeError("/private/path is broken"))
    with patch.dict(
        sys.modules, {"pocket_tts": types.SimpleNamespace(TTSModel=types.SimpleNamespace(load_model=load))}
    ):
        loaded, error = worker["_load_model"]()

    assert loaded is False and "RuntimeError" in error and "private" not in error


def test_no_answer_is_built_from_an_exception_s_text():
    source = render_template()

    assert "str(e)" not in source and "str(exc)" not in source
