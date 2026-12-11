# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Seconds a restart waits for the HTTP response that scheduled it to flush (#816, #22946).

One definition for every deferred restart: the SLM's service restarts and the backend's reload restart read
the same registered setting (``AUTOBOT_SLM_RESTART_FLUSH_DELAY_SECONDS``). Read through ``env_float_clamped``:
a malformed value falls back to the default with a warning instead of raising at import time.
"""

from autobot_shared.env_utils import env_float_clamped

RESPONSE_FLUSH_DELAY_SECONDS = env_float_clamped("AUTOBOT_SLM_RESTART_FLUSH_DELAY_SECONDS", 1.0, 0.0, 60.0)
