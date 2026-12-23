# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Re-export of the one ``response_failed`` definition, which lives in ``autobot_shared`` (#22602)."""

from autobot_shared.llm_response_failure import response_failed

__all__ = ["response_failed"]
