# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``response_failed``: an LLM response carrying an ``error`` is a failure, logged once (#22602, #21917)."""

import logging
import types
from unittest.mock import MagicMock

import pytest

from llm_shared import response_failure


def _response(error=None):
    return types.SimpleNamespace(error=error, content="")


def test_response_failed_true_and_warns_on_error(caplog):
    with caplog.at_level(logging.WARNING):
        assert response_failure.response_failed(_response(error="boom"), what="Unit") is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "boom" in warnings[0].getMessage()


@pytest.mark.parametrize("error", [None, "", "   ", MagicMock(), 0, {"k": "v"}])
def test_response_failed_false_without_error(error, caplog):
    with caplog.at_level(logging.WARNING):
        assert response_failure.response_failed(_response(error=error), what="Unit") is False
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
