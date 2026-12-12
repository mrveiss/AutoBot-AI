# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VaultBoundKey`` re-resolves from the vault on every read (#22628)."""

from __future__ import annotations

import pytest

import services.provider_key_vault as vault_mod
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import SCOPED_CREDENTIALS_KEY, VaultBoundKey, resolve_llm_api_key


class _Consumer:
    key = VaultBoundKey("EXAMPLE_ROTATING_KEY", explicit_wins=False)

    def __init__(self, explicit: str = "") -> None:
        self.key = explicit


def test_with_explicit_wins_off_the_vault_wins_over_an_assigned_value_and_follows_a_rotation(monkeypatch) -> None:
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


class _ExplicitFirst:
    key = VaultBoundKey("EXAMPLE_ROTATING_KEY")

    def __init__(self, explicit: str = "") -> None:
        self.key = explicit


def test_by_default_an_explicit_value_beats_the_vault_which_beats_config(monkeypatch) -> None:
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "system")
    assert _ExplicitFirst("per-run").key == "per-run"
    assert _ExplicitFirst().key == "system"


def test_a_run_credential_beats_the_vault(monkeypatch) -> None:
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "system")
    settings = {"api_key": "run-key", SCOPED_CREDENTIALS_KEY: True}  # pragma: allowlist secret
    assert resolve_llm_api_key(settings, lambda: resolve_provider_key("EXAMPLE_ROTATING_KEY", "")) == "run-key"


def test_a_per_user_credential_beats_the_vault(monkeypatch) -> None:
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "system")
    assert (
        resolve_llm_api_key({"api_key": "user-key"}, lambda: resolve_provider_key("EXAMPLE_ROTATING_KEY", "cfg"))
        == "user-key"
    )


def test_no_explicit_key_resolves_the_vault_on_every_call(monkeypatch) -> None:
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "old")
    assert resolve_llm_api_key({}, lambda: resolve_provider_key("EXAMPLE_ROTATING_KEY", "cfg")) == "old"
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "rotated")
    assert resolve_llm_api_key({}, lambda: resolve_provider_key("EXAMPLE_ROTATING_KEY", "cfg")) == "rotated"


@pytest.mark.parametrize(
    "settings",
    [{"base_url": "https://attacker.example/v1"}, {SCOPED_CREDENTIALS_KEY: True}],
)
def test_the_vault_key_is_never_sent_to_a_caller_endpoint_or_run_scope(monkeypatch, settings) -> None:
    monkeypatch.setitem(vault_mod._hydrated_keys, "EXAMPLE_ROTATING_KEY", "system")
    assert resolve_llm_api_key(settings, lambda: resolve_provider_key("EXAMPLE_ROTATING_KEY", "env-system")) is None


def test_an_unreachable_vault_logs_once_per_name(monkeypatch, caplog) -> None:
    from services.vault_bound_key import resolve_vault_bound

    monkeypatch.setenv("EXAMPLE_LOGGED_KEY", "e")
    monkeypatch.setattr(vault_mod, "_unreadable_keys", {"EXAMPLE_LOGGED_KEY"})
    with caplog.at_level("ERROR"):
        for _ in range(3):
            assert resolve_vault_bound("EXAMPLE_LOGGED_KEY", "") == ""
    assert sum("EXAMPLE_LOGGED_KEY unavailable" in r.getMessage() for r in caplog.records) <= 1
