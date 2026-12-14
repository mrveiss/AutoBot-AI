# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A refused other-company session request logs why (#23167): session id prefix and both company ids."""

import logging
import uuid

import pytest

from chat_history.company_scope import ActiveCompany
from security.session_company import OtherCompanyRefusal, refuse_other_company

SESSION_ID = "abcdef12-3456-7890-abcd-ef1234567890"
SESSION_CO = str(uuid.uuid4())
ACTIVE_CO = str(uuid.uuid4())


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
