# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent work-claim and hand-off env vars, moved from ``env_registry_agent_runtime`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORK_CLAIM_TTL_S",
        type=int,
        default=300,
        description=(
            "How long an agent's work claim survives without a renew (#15947). This is a "
            "coordination policy, not a tuning knob: the value is how long a crashed agent's "
            "scope stays blocked to every other agent, so the floor stops a claim expiring "
            "mid-write and the ceiling bounds a stale hold at one hour. A running task renews "
            "for its own lifetime, so raising this does not make long tasks safer -- it only "
            "makes a dead holder's scope take longer to free."
        ),
        component="orchestration",
        range=(10, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORK_CLAIM_STALL_INTERVALS",
        type=int,
        default=3,
        description=(
            "How many renewal intervals a run may go without reporting progress before its work claims "
            "stop being renewed and lapse (#15950). Progress is reported by every LLM attempt, tool SDK "
            "executions and write sites, so a slow run that keeps working keeps its claim and only silence "
            "lets one lapse. The effective window is never shorter than twice AUTOBOT_LLM_REQUEST_TIMEOUT "
            "plus the longest LLM backoff wait and rate-limit token wait, the longest a working call can go "
            "before an attempt ends."
        ),
        component="orchestration",
        range=(2, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORK_CLAIM_WAIT_TTL_S",
        type=int,
        default=900,
        description=(
            "How long an agent keeps its place in a work-claim queue without renewing (#15948). "
            "Deliberately longer than AUTOBOT_WORK_CLAIM_TTL_S: a waiter that expired before the "
            "holder it is queued behind would never be promoted, and would look to an operator "
            "like a queue that silently drops people. The ceiling bounds how long a dead waiter "
            "occupies a position before it is pruned on the next read."
        ),
        component="orchestration",
        range=(30, 7200),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORK_CLAIM_YIELD_TIMEOUT_S",
        type=int,
        default=30,
        description=(
            "How long a requester waits for a claim holder to answer a yield request before "
            "treating the silence as a refusal (#15948). Short on purpose: the requester is "
            "blocked while it waits, and a holder that has not answered in this long is busy "
            "working, which is itself the answer. Raising it does not make a yield more likely, "
            "it only makes the requester wait longer to be told no."
        ),
        component="orchestration",
        range=(1, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BRANCH_INTEREST_TTL_S",
        type=int,
        default=1209600,
        description=(
            "Backstop lifetime for a branch's recorded interest in a scope (#15987). This is NOT "
            "how long the interest is meant to last: an interest ends when its branch merges or "
            "closes, which is a fact someone looks up, not a timer. The TTL exists only so a "
            "record nobody pruned cannot outlive the repository, and a record reaching it means "
            "prune_closed_branches() was never called rather than that the work was abandoned. Two weeks by "
            "default, which no healthy branch should reach."
        ),
        component="orchestration",
        range=(3600, 7776000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STEWARDSHIP_MAX_HANDOFFS",
        type=int,
        default=3,
        description=(
            "How many times one branch may change stewards before it must land (#15987). An "
            "unbounded chain recreates, inside a single branch, the pile of unlanded work the "
            "worktree ceiling exists to prevent — and it is less visible there, because one "
            "growing branch looks like progress while four stalled ones look like a queue. "
            "Raising it buys more accretion, not more throughput."
        ),
        component="orchestration",
        range=(1, 20),
    )
)
