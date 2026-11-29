# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``LazyProviderKey`` re-resolves from the vault on every read (#22628)."""

from __future__ import annotations

import services.provider_key_vault as vault_mod
from services.vault_bound_key import LazyProviderKey


class _Consumer:
    key = LazyProviderKey("EXAMPLE_ROTATING_KEY")

    def __init__(self, explicit: str = "") -> None:
        self.key = explicit


def test_the_vault_wins_over_an_assigned_value_and_follows_a_rotation(monkeypatch) -> None:
    consumer = _Consumer("assigned")
    assert consumer.key == "assigned"
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "old")
    assert consumer.key == "old"
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "rotated")
    assert consumer.key == "rotated"


def test_a_refused_vault_key_reads_as_empty(monkeypatch) -> None:
    monkeypatch.setenv("EXAMPLE_ROTATING_KEY", "env-value")
    monkeypatch.setattr(vault_mod, "_unreadable_keys", {"EXAMPLE_ROTATING_KEY"})
    assert _Consumer().key == ""
