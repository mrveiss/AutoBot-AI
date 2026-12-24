# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Destinations of the speech libraries that make their own HTTP requests (#18229, #23678).

The library fixes the request URL; these are what the egress policy is asked about before the call.
"""

GOOGLE_WEB_SPEECH_URL = "https://www.google.com/speech-api/v2/recognize"
GOOGLE_TRANSLATE_TTS_URL = "https://translate.google.com/translate_tts"
