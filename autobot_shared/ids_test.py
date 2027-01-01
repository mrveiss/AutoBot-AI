# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The id helper returns UUIDv7 ids that only grow (#15941)."""

import time
import uuid

from autobot_shared.ids import time_ordered_id

_MANY = 20_000


def _millisecond(value: uuid.UUID) -> int:
    """The Unix millisecond in the top 48 bits of a UUIDv7."""
    return value.int >> 80


def test_it_is_a_version_7_rfc_4122_uuid():
    value = time_ordered_id()

    assert isinstance(value, uuid.UUID)
    assert value.version == 7
    assert value.variant == uuid.RFC_4122


def test_the_top_bits_are_the_creation_time():
    before = time.time_ns() // 1_000_000
    stamp = _millisecond(time_ordered_id())
    after = time.time_ns() // 1_000_000

    # The library may run a little ahead of the clock to keep the order.
    assert before <= stamp <= after + 1_000


def test_ids_only_grow_also_within_one_millisecond():
    ids = [time_ordered_id() for _ in range(_MANY)]

    assert len({_millisecond(i) for i in ids}) < _MANY, "no two ids shared a millisecond, so nothing was proved"
    assert all(earlier < later for earlier, later in zip(ids, ids[1:]))
