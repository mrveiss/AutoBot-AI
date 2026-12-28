# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a local speech model may be loaded now (#24187). All BLOCKING: they read the saved choice and the cache."""

from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_MODEL


def _in_cache(model_id: str) -> bool:
    from autobot_shared.pinned_model_registry import cached_snapshot

    return cached_snapshot(model_id) is not None


def default_model_here() -> bool:
    """True when the default speech model is complete on this host. A load never fetches it (#24022)."""
    return _in_cache(SPEECH_TO_TEXT_MODEL)


def may_load(model_id: str = SPEECH_TO_TEXT_MODEL) -> bool:
    """Not before recognition is chosen. The default model only when it is here; any model for a provider likewise.

    With an external provider chosen a local model only names a turn's or a file's language.
    """
    from voice_processing.providers import selection  # here: it loads the cloud providers

    choice = selection.recognition_choice()
    if choice is None:
        return False
    if model_id == SPEECH_TO_TEXT_MODEL:
        return default_model_here()
    return choice == selection.LOCAL or _in_cache(model_id)
