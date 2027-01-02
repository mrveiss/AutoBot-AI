# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env vars for the approval gate's background work (services/approval_expiry_scheduler.py, #18412)."""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_EXPIRY_SWEEP_INTERVAL_S",
        type=float,
        default=60.0,
        range=(1, None),
        description=(
            "Seconds between sweeps that move pending approvals past their expires_at to EXPIRED and "
            "resume the work that was waiting on them as expired (services/approval_expiry_scheduler.py, "
            "#18412). A sweep only changes status; it deletes nothing. A past-expiry approve is refused "
            "at decision time regardless, so this bounds how long an unanswered request keeps its "
            "source waiting. Minimum 1."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CONVERSATION_FILE_CLEANUP_PROPOSAL_INTERVAL_S",
        type=float,
        default=3600.0,
        range=(60, None),
        description=(
            "Seconds between sweeps that propose the removal of deleted conversation files whose retention time "
            "has passed (services/conversation_file_cleanup_scheduler.py, #20487). A sweep only asks: a person "
            "decides in the Approvals inbox, and no file is removed without that. Minimum 60."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_DECISION_TTL_SECONDS",
        type=int,
        default=7200,
        description=(
            "How long the per-approval decision claim is held (#20674): longer than the longest command a "
            "decision can start (AUTOBOT_SECURE_COMMAND_TIMEOUT_S, max 3600) plus the retries that persist the "
            "cleared record, so a second worker cannot win the claim while the command runs. Also the crash "
            "safety net: a claim held by a worker that died is freed after this many seconds. A run that fails "
            "releases its claim at once; a successful run keeps it."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_DECIDED_MARKER_TTL_SECONDS",
        type=int,
        default=2592000,
        description=(
            "How long the durable decided marker of an approval lives (#21174), keyed by its original command id "
            "and written atomically with the decision claim. Must outlast the session record (7 days) and the "
            "chat-history window, so a rebuild from chat history never makes a decided approval decidable "
            "again. A failed run clears it with its claim; a successful run keeps it."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_CLOSED_TOMBSTONE_TTL_SECONDS",
        type=int,
        default=2592000,
        description=(
            "How long the closed tombstone of an agent terminal session lives (#21202). It is written "
            "atomically when the session closes and refuses any later save or decision from another "
            "worker, so it must outlast the session record and every worker's cached copy; a value "
            "below the decided-marker minimum is raised to it."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_INTERPRETATION_TTL_SECONDS",
        type=int,
        default=7200,
        description=(
            "How long the per-session interpretation ownership key lives (#21202). It frees a turn that "
            "died without releasing its token."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_INTERPRETATION_HANDOFF_SECONDS",
        type=float,
        default=15.0,
        description=(
            "How long the worker that ran an approved command waits for a live chat turn to take the "
            "interpretation before it takes it over (#21202)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_INTERPRETATION_RECHECK_SECONDS",
        type=float,
        default=0.25,
        description=(
            "How often the worker waiting for a live chat turn re-reads the interpretation ownership key (#21202)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_POLL_MAX_WAIT_SECONDS",
        type=int,
        default=3600,
        description=(
            "How long the in-app approval gate waits for a decision before denying. A remote "
            "approval reply is correlatable for no longer than this (#14677)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_MISMATCH_GRACE_SECONDS",
        type=int,
        default=10,
        description=(
            "Seconds the in-app approval gate waits for a command missing from the terminal history "
            "to appear before giving the approval up as mismatched."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLACK_IDENTITY_TTL_SECONDS",
        type=int,
        default=300,
        description=(
            "How long a verified Slack identity (the user id Slack's auth.test returns for a person's own "
            "stored user token) is cached before Slack is asked again. Each use of a Slack remote approval "
            "target re-confirms its sender through that cache, so a token revoked at Slack stops admitting "
            "that person, and the target is dropped, within this many seconds. Deleting or rotating the "
            "stored secret takes effect at once, not after this delay (#23307)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLACK_AUTH_TEST_TIMEOUT_SECONDS",
        type=float,
        default=15.0,
        description=(
            "How long one Slack auth.test call (verifying a person's stored user token for a remote approval "
            "target) may take before Slack counts as unreachable. An unreachable Slack keeps an existing target "
            "and refuses a new registration with a retryable error (#23307)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLACK_APPROVAL_BREAKER_FAILURE_THRESHOLD",
        type=int,
        default=3,
        range=(1, None),
        description=(
            "Consecutive Redis failures in the Slack approval thread store (services/slack_approval_integration.py) "
            "before its circuit breaker opens and the store skips Redis until the recovery timeout passes (#18554)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLACK_APPROVAL_BREAKER_RECOVERY_TIMEOUT_S",
        type=float,
        default=60.0,
        range=(1, None),
        description=(
            "Seconds the Slack approval thread store's circuit breaker stays open before one probe call is "
            "allowed to test Redis again (#18554)."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_RUN_CHECK_TIMEOUT_S",
        type=float,
        default=10.0,
        range=(0.1, 300.0),
        description=(
            "Seconds the check whether a waiting request can still run may take (services/approval_action_facts.py, "
            "#24664). A check that runs out of time claims nothing and the decision goes on."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_APPROVAL_OUTCOME_LIST_DAYS",
        type=int,
        default=30,
        range=(1, 3650),
        description=(
            "Days an approval whose action did not complete stays listed for the person who approved it "
            "(api/approval_gates_outcomes.py, #24664). The approval and its comments are kept."
        ),
        component="approvals",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUTORESEARCH_APPROVAL_WAIT_SECONDS",
        type=float,
        default=60.0,
        range=(1, None),
        description=(
            "Seconds an autoresearch run waits for an administrator to decide on a significant improvement "
            "before it goes on without a yes. The request expires with the wait, so a later decision is refused "
            "(services/autoresearch/approval_gate.py, #13421)."
        ),
        component="approvals",
    )
)
