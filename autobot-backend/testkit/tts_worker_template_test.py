# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The loader runs the template's code, and nothing else (#21363)."""

import pytest

from testkit.tts_worker_template import load_tts_worker_template, render_template


def test_rendering_uses_the_roles_own_defaults():
    source = render_template()
    assert "{{" not in source and 'TTS_PORT = int(os.getenv("TTS_PORT", "8083"))' in source


def test_a_changed_template_changes_what_the_tests_get():
    """The instrument check: a deliberate edit to the template is visible through the loader."""
    changed = load_tts_worker_template(
        {"_STREAM_CHUNK_MS"}, transform=lambda s: s.replace("_STREAM_CHUNK_MS = 250", "_STREAM_CHUNK_MS = 999")
    )
    assert changed["_STREAM_CHUNK_MS"] == 999
    assert load_tts_worker_template({"_STREAM_CHUNK_MS"})["_STREAM_CHUNK_MS"] == 250


def test_only_the_requested_closure_runs():
    namespace = load_tts_worker_template({"_compute_degraded_state"})
    assert "_load_model" not in namespace and "app" not in namespace and "_model" not in namespace


def test_an_unknown_name_is_an_error_not_an_empty_namespace():
    with pytest.raises(KeyError):
        load_tts_worker_template({"_no_such_helper"})
