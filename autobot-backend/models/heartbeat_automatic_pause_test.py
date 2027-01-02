# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one definition of an automatic pause, over the values ``paused_by`` holds (#8734)."""

from __future__ import annotations

import pytest

from models.heartbeat import AgentRuntimeState, HeartbeatStatus, holds_automatic_pause, is_automatic_pauser

AUTOMATIC = [
    "budget_policy",
    "budget_policy:policy-1",
    "system",
    "system:budget",
    "service:slm",
    "rule:x",
    "",
    " ",
    None,
]
PEOPLE = ["00000000-0000-4000-8000-000000008734", "principal-7", "admin", "alice", "user", "user:alice"]


def _state(paused_by: str | None, status: HeartbeatStatus = HeartbeatStatus.PAUSED) -> AgentRuntimeState:
    return AgentRuntimeState(agent_id="a1", status=status.value, paused_by=paused_by)


@pytest.mark.parametrize("paused_by", AUTOMATIC)
def test_a_pauser_that_names_no_person_is_automatic(paused_by):
    assert is_automatic_pauser(paused_by)
    assert holds_automatic_pause(_state(paused_by))


@pytest.mark.parametrize("paused_by", PEOPLE)
def test_a_person_is_not_automatic(paused_by):
    assert not is_automatic_pauser(paused_by)
    assert not holds_automatic_pause(_state(paused_by))


@pytest.mark.parametrize(
    ("status", "paused_by", "held"),
    [
        (HeartbeatStatus.ERROR, "budget_policy:policy-1", True),  # an error keeps the pause before it
        (HeartbeatStatus.ERROR, None, False),
        (HeartbeatStatus.ERROR, "alice", False),
        (HeartbeatStatus.ACTIVE, "budget_policy:policy-1", False),
        (HeartbeatStatus.DISABLED, "budget_policy:policy-1", False),
        (HeartbeatStatus.TERMINATED, "budget_policy:policy-1", False),
    ],
)
def test_only_a_paused_agent_or_one_in_error_holds_a_pause(status, paused_by, held):
    assert holds_automatic_pause(_state(paused_by, status)) is held


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("status", [HeartbeatStatus.PAUSED, HeartbeatStatus.ERROR])
def test_the_enabled_switch_does_not_end_an_automatic_pause(status, enabled):
    state = _state("budget_policy:policy-1", status)
    with pytest.raises(ValueError):
        state.heartbeat_enabled = enabled
    assert (state.status, state.paused_by) == (status.value, "budget_policy:policy-1")


def test_the_enabled_switch_works_after_a_persons_pause():
    state = _state("alice")
    state.pre_pause_status = HeartbeatStatus.DISABLED.value
    state.heartbeat_enabled = True
    assert (state.status, state.paused_by, state.pre_pause_status) == (HeartbeatStatus.ACTIVE.value, None, None)
