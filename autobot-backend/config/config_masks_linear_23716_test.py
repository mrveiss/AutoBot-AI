# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Matching list items is linear in the length of the list, counted in calls and comparisons (#23716)."""

import pytest

import config.config_masks as config_masks
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER

_SIZE = 200


def test_named_items_are_indexed_once(monkeypatch):
    calls = []
    real = config_masks._identity
    monkeypatch.setattr(config_masks, "_identity", lambda item: calls.append(1) or real(item))
    live = {"hosts": [{"name": f"n{i}", "password": f"pw{i}"} for i in range(_SIZE)]}
    sent = {"hosts": [{"name": f"n{i}", "password": REDACTED_PLACEHOLDER} for i in reversed(range(_SIZE))]}

    restored = config_masks.restore_masks(sent, live)

    assert restored["hosts"] == live["hosts"][::-1]
    assert len(calls) <= 10 * _SIZE  # each list is walked a fixed number of times, never once per item


class _Counted(str):
    """A string that counts how often it is compared."""

    compared = 0
    __hash__ = str.__hash__

    def __eq__(self, other):
        _Counted.compared += 1
        return str.__eq__(self, other)


@pytest.mark.parametrize("field", ["plain", "unnamed"])
def test_items_without_a_name_are_not_compared_pair_by_pair(field):
    texts = [_Counted(f"item-{i}") for i in range(_SIZE)]
    live = texts if field == "plain" else [{"value": text} for text in texts]
    sent = list(reversed(live))
    _Counted.compared = 0

    assert config_masks.restore_masks({"items": sent}, {"items": live})["items"] == sent
    assert _Counted.compared <= 20 * _SIZE
