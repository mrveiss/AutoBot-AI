# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the unified AUTOBOT_GUARD_PROFILE switch (GH#11150).

Acceptance criteria:
  - The profile selects a documented guard matrix (minimal / standard / strict).
  - Per-guard env vars override the profile.
  - The default (standard) profile reproduces today's AgentLoopConfig defaults.
  - Unknown/unset profile falls back to standard.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_loop.guard_profile import (
    DEFAULT_PROFILE,
    GUARD_PROFILES,
    resolve_guard_config_overrides,
    resolve_profile_name,
)
from agent_loop.loop import AgentLoop
from agent_loop.types import AgentLoopConfig

_GUARD_FIELDS = (
    "require_approval_for_sensitive",
    "pre_action_verifier_enabled",
    "halt_on_stagnation",
    "abstain_on_low_confidence",
    "max_identical_tool_calls",
)


@pytest.fixture(autouse=True)
def _clear_guard_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "AUTOBOT_GUARD_PROFILE",
        "AUTOBOT_GUARD_REQUIRE_APPROVAL",
        "AUTOBOT_GUARD_VERIFIER",
        "AUTOBOT_GUARD_STAGNATION_HALT",
        "AUTOBOT_GUARD_ABSTAIN",
        "AUTOBOT_GUARD_MAX_IDENTICAL",
    ):
        monkeypatch.delenv(var, raising=False)


class TestProfileName:
    def test_unset_is_standard(self) -> None:
        assert resolve_profile_name() == "standard"

    def test_unknown_falls_back_to_standard(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "bananas")
        assert resolve_profile_name() == DEFAULT_PROFILE

    def test_case_insensitive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "STRICT")
        assert resolve_profile_name() == "strict"


class TestOverrides:
    def test_standard_has_no_overrides(self) -> None:
        assert resolve_guard_config_overrides() == {}

    def test_minimal_relaxes_guards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "minimal")
        o = resolve_guard_config_overrides()
        assert o["require_approval_for_sensitive"] is False
        assert o["pre_action_verifier_enabled"] is False
        assert o["max_identical_tool_calls"] == 5

    def test_strict_tightens_guards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "strict")
        o = resolve_guard_config_overrides()
        assert o["require_approval_for_sensitive"] is True
        assert o["max_identical_tool_calls"] == 2

    def test_per_guard_env_overrides_profile(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "minimal")
        # minimal disables approval; explicit env re-enables it.
        monkeypatch.setenv("AUTOBOT_GUARD_REQUIRE_APPROVAL", "1")
        monkeypatch.setenv("AUTOBOT_GUARD_MAX_IDENTICAL", "9")
        o = resolve_guard_config_overrides()
        assert o["require_approval_for_sensitive"] is True
        assert o["max_identical_tool_calls"] == 9

    def test_invalid_int_override_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_MAX_IDENTICAL", "not-a-number")
        assert "max_identical_tool_calls" not in resolve_guard_config_overrides()


class TestConfigMapping:
    def test_standard_equals_default_config(self) -> None:
        profiled = AgentLoopConfig.with_guard_profile()
        default = AgentLoopConfig()
        for field_name in _GUARD_FIELDS:
            assert getattr(profiled, field_name) == getattr(default, field_name)

    def test_strict_profile_applied_to_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "strict")
        cfg = AgentLoopConfig.with_guard_profile()
        assert cfg.max_identical_tool_calls == 2
        assert cfg.abstain_on_low_confidence is True

    def test_explicit_override_wins_over_profile(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "strict")
        cfg = AgentLoopConfig.with_guard_profile(max_identical_tool_calls=7)
        assert cfg.max_identical_tool_calls == 7


class TestLoopWiring:
    def _loop(self, config: AgentLoopConfig | None = None) -> AgentLoop:
        event_stream = MagicMock()
        event_stream.get_latest = AsyncMock(return_value=[])
        event_stream.publish = AsyncMock()
        return AgentLoop(event_stream=event_stream, config=config)

    def test_no_config_applies_profile(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "minimal")
        loop = self._loop()
        assert loop.config.require_approval_for_sensitive is False
        assert loop.config.max_identical_tool_calls == 5

    def test_explicit_config_is_respected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AUTOBOT_GUARD_PROFILE", "minimal")
        # Caller passes an explicit config → profile must NOT override it.
        explicit = AgentLoopConfig(require_approval_for_sensitive=True, max_identical_tool_calls=3)
        loop = self._loop(config=explicit)
        assert loop.config.require_approval_for_sensitive is True
        assert loop.config.max_identical_tool_calls == 3

    def test_default_loop_matches_today(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loop = self._loop()
        default = AgentLoopConfig()
        for field_name in _GUARD_FIELDS:
            assert getattr(loop.config, field_name) == getattr(default, field_name)


class TestIdenticalCallDefault:
    """The dataclass default is 2 (#13764), and `standard` must not shadow it."""

    def test_the_default_is_two(self) -> None:
        """Pinned so a silent revert to 3 fails here rather than in production.

        Safe at 2 only because #13590 made the production counter key on
        (call fingerprint, result hash): a repeat counts only when the result is
        unchanged, so polling resets and is unaffected by this number.
        """
        assert AgentLoopConfig().max_identical_tool_calls == 2

    def test_standard_carries_no_overrides_at_all(self) -> None:
        """The invariant from #13590: `standard` reproduces the dataclass exactly.

        An override here — even one spelling the same value — would mean the
        dataclass default silently stops governing the default profile.
        """
        assert GUARD_PROFILES["standard"] == {}

    def test_standard_mirrors_every_dataclass_default(self) -> None:
        """AC: `standard` still mirrors the dataclass, field for field."""
        profiled = AgentLoopConfig.with_guard_profile()
        default = AgentLoopConfig()

        for field_name in _GUARD_FIELDS:
            assert getattr(profiled, field_name) == getattr(default, field_name), field_name

    def test_strict_is_no_longer_stricter_on_this_field(self) -> None:
        """`strict` keeps its explicit 2 for readability; it is now redundant.

        Recorded rather than removed — if the dataclass default moves again,
        this is where the redundancy stops being true.
        """
        assert GUARD_PROFILES["strict"]["max_identical_tool_calls"] == AgentLoopConfig().max_identical_tool_calls

    def test_minimal_still_relaxes_it(self) -> None:
        assert GUARD_PROFILES["minimal"]["max_identical_tool_calls"] > AgentLoopConfig().max_identical_tool_calls

    def test_the_env_escape_hatch_restores_the_old_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Deployments wanting 3 back need no code change (#13764's blast radius)."""
        monkeypatch.setenv("AUTOBOT_GUARD_MAX_IDENTICAL", "3")

        assert AgentLoopConfig.with_guard_profile().max_identical_tool_calls == 3


@pytest.mark.parametrize(
    ("env_var", "field"),
    [
        ("AUTOBOT_GUARD_REQUIRE_APPROVAL", "require_approval_for_sensitive"),
        ("AUTOBOT_GUARD_VERIFIER", "pre_action_verifier_enabled"),
        ("AUTOBOT_GUARD_STAGNATION_HALT", "halt_on_stagnation"),
        ("AUTOBOT_GUARD_ABSTAIN", "abstain_on_low_confidence"),
    ],
)
@pytest.mark.parametrize(
    ("raw", "expected"), [("", True), ("on", True), ("true", True), ("ture", True), ("off", False)]
)
def test_a_typo_never_switches_a_guard_off(monkeypatch, env_var, field, raw, expected):
    """#17855: only an explicit falsy value turns a default-on guard off."""
    monkeypatch.setenv(env_var, raw)
    assert getattr(AgentLoopConfig.with_guard_profile(), field) is expected
