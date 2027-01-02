# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The offline Sphinx half of the generic engine, as a local speech provider (#23678, #18229)."""

from importlib.util import find_spec
from typing import List

from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.speech_recognition import SpeechRecognitionEngine, local_unavailable_reason


class SphinxProvider(GenericProvider):
    """Local recognition with pocketsphinx: the audio never leaves this host."""

    is_external = False

    def __init__(self):
        """An engine that is not allowed to call Google."""
        self.engine = SpeechRecognitionEngine(use_google=False)

    def is_available(self) -> bool:
        """True when both SpeechRecognition and pocketsphinx are installed."""
        return super().is_available() and find_spec("pocketsphinx") is not None

    def _unavailable_reason(self) -> str:
        """The library first; with it there, what is missing is pocketsphinx (#24379)."""
        if not super().is_available():
            return "Sphinx (local): the SpeechRecognition library is not available"
        return local_unavailable_reason()

    @property
    def provider_name(self) -> str:
        return "Sphinx (local)"

    @property
    def supported_languages(self) -> List[str]:
        """pocketsphinx ships an English model only."""
        return ["en"]
