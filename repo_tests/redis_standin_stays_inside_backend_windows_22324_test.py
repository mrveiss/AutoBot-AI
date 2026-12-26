# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""autobot-backend's Redis stand-in does not outlive its windows (#22324, #13084).

Inside them it swaps the genuine module's ``_get_connection_manager``. A test outside autobot-backend/ must
see the genuine accessor, or autobot_shared's own Redis tests would be testing the stand-in.
"""

import importlib

import pytest


def test_the_connection_manager_accessor_is_the_genuine_one():
    pytest.importorskip("redis")
    accessor = importlib.import_module("autobot_shared.redis_client")._get_connection_manager

    assert (accessor.__module__, accessor.__name__) == ("autobot_shared.redis_client", "_get_connection_manager")
