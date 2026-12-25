#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Turn a failed multi-modal result into an error the route's envelope answers (#22964)."""

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from multimodal_processor import MultimodalResult
from multimodal_processor.models import USER_ERROR_KEY

logger = get_logger(__name__)

PROCESSING_FAILED = "Multi-modal processing failed"


def raise_if_failed(result: MultimodalResult, operation: str) -> None:
    """A failed result reaches ``@with_error_handling`` as a 500 envelope, never a 200 ``success:false``.

    The processor's ``error_message`` can carry raw exception text, so it goes to the log only; the raised
    message is fixed. The exception is a failure whose processor stated words for the user (#23731).
    """
    if not result.success:
        logger.error("%s: processing result %s failed: %s", operation, result.result_id, result.error_message)
        told = (result.metadata or {}).get(USER_ERROR_KEY)
        if told:
            raise HTTPException(status_code=told["status"], detail=told["detail"])
        raise RuntimeError(PROCESSING_FAILED)
