# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each test builds its own secrets manager (#14116).

Importing ``fresh_secrets_manager`` into a test module applies it to every test there.
"""

import pytest

import api.secrets as secrets_api


@pytest.fixture(autouse=True)
def fresh_secrets_manager():
    # Taken before the test: a test may replace the getter, and that is undone only
    # after this teardown has run.
    getter = secrets_api.get_secrets_manager
    yield
    getter.reset()
