# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Listing connector types must not load the speech stack (#23195, the #17138 lazy contract).

``ConnectorRegistry.list_types()`` imports every connector module the registry knows about. The
``voice_processing`` package ``__init__`` loads the speech recognition and TTS engines, and ``media.audio``
loads diarization and ffmpeg, so a connector module that imports either at module level puts the whole speech
stack on the connector picker's path. A connector that needs them imports them inside the function that uses
them.

Run in a fresh interpreter: the test session has already imported both packages by the time this runs.
"""

from __future__ import annotations

from tests.helpers._fresh_interpreter import run_fresh

_SPEECH_PACKAGES = ("voice_processing", "media.audio")


def _speech_modules_loaded_by(extra_imports: tuple[str, ...] = ()) -> str:
    """Import every module the listing loads (gated ones whatever their flag), plus *extra_imports*."""
    script = (
        "import importlib, sys; "
        "from knowledge.connectors import registry; "
        "modules = list(registry._LAZY_MODULES.values()) "
        "+ [m for m, _flag in registry._FEATURE_GATED_MODULES.values()] "
        f"+ {list(extra_imports)!r}; "
        "[importlib.import_module(m) for m in modules]; "
        f"roots = {_SPEECH_PACKAGES!r}; "
        "leaked = sorted(n for n in sys.modules if any(n == r or n.startswith(r + '.') for r in roots)); "
        "print('LEAKED:' + ','.join(leaked) if leaked else 'CLEAN')"
    )
    result = run_fresh(script, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_listing_connector_types_loads_no_speech_module():
    out = _speech_modules_loaded_by()
    assert "CLEAN" in out, out


def test_contrast_a_module_level_speech_import_on_the_listing_path_is_reported():
    out = _speech_modules_loaded_by(("voice_processing.hallucination_filter",))
    assert "LEAKED:" in out and "voice_processing.hallucination_filter" in out, out
