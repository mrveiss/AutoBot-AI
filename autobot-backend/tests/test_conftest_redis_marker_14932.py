# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Which backend tests get the real Redis client, and which get the stand-in (#14932)."""

from types import SimpleNamespace

import pytest

from autobot_shared.live_service_probe import LIVE_TESTS_ENV, require_live_endpoint
from autobot_shared.ssot_config import config
from testkit.redis_standin import wants_live_redis


def _item(*marks: str):
    return SimpleNamespace(get_closest_marker=lambda name: name if name in marks else None)


def test_a_unit_test_gets_no_redis_client() -> None:
    from autobot_shared.redis_client import get_redis_client

    assert get_redis_client(database="testing") is None


@pytest.mark.integration
def test_a_marked_test_gets_the_real_client_in_a_run_that_opted_in() -> None:
    require_live_endpoint(config.redis_url, what="Redis")

    from autobot_shared.redis_client import get_redis_client

    assert get_redis_client(database="testing") is not None


@pytest.mark.parametrize(
    "marks,opted_in,live",
    [
        (("integration",), "1", True),
        (("distributed",), "1", True),
        (("integration",), "0", False),
        (("slow",), "1", False),
        ((), "1", False),
    ],
)
def test_only_an_opted_in_marked_test_leaves_the_stand_in(monkeypatch, marks, opted_in, live) -> None:
    monkeypatch.setenv(LIVE_TESTS_ENV, opted_in)

    assert bool(wants_live_redis(_item(*marks))) is live
