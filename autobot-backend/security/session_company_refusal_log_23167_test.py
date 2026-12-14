# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A refused other-company session request logs why (#23167): session id prefix and both company ids."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from chat_history.company_scope import ActiveCompany
from security.session_company import OtherCompanyRefusal, refuse_other_company, session_in_company

SESSION_ID = "abcdef12-3456-7890-abcd-ef1234567890"
SESSION_CO = "5d1c2b3a-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
ACTIVE_CO = "7a8b9c0d-1e2f-4a3b-9c4d-5e6f7a8b9c0d"


def test_a_refusal_logs_one_warning_naming_the_prefix_and_both_companies(caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OtherCompanyRefusal):
            refuse_other_company(ActiveCompany(ACTIVE_CO), SESSION_CO, SESSION_ID)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert SESSION_ID[:8] in message
    assert SESSION_CO in message
    assert ACTIVE_CO in message
    assert SESSION_ID not in message


def test_an_allowed_request_logs_nothing(caplog):
    with caplog.at_level(logging.DEBUG):
        refuse_other_company(ActiveCompany(ACTIVE_CO), ACTIVE_CO, SESSION_ID)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_the_event_filter_refuses_another_company_silently(caplog):
    manager = MagicMock(get_session_company=AsyncMock(return_value=SESSION_CO))
    with caplog.at_level(logging.DEBUG):
        allowed = asyncio.run(session_in_company(manager, SESSION_ID, ActiveCompany(ACTIVE_CO)))
    assert allowed is False
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
