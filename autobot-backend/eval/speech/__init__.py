# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech accuracy measurements: word errors, speaker errors, and the commands that report them.

Both commands run from ``autobot-backend`` and keep audio on this host:

* ``python -m eval.speech.tts_round_trip`` -- is the speech output understood? (#21362)
* ``python -m eval.speech.meetings`` -- the transcriber on a set of meetings (#23654)
"""
