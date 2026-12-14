# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env vars for the batch-load dispatch (api/batch_dispatch.py, #18765).

A sibling of ``env_registry_backend_services.py``, which sits too close to the file-size ceiling
to take them. Also holds the PR merge-conflict gate retry knobs (#19769) and the LLM-call bounds for
routing and task chat (#19649).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BATCH_LOAD_MAX_REQUESTS",
        type=int,
        default=20,
        description=(
            "Most sub-requests one POST /api/batch-jobs/load call may carry "
            "(api/batch_dispatch.py, #18765). A larger batch is refused with 400 before any "
            "sub-request is dispatched. Clamped to 1..100."
        ),
        component="backend",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BATCH_LOAD_TIMEOUT_SECONDS",
        type=float,
        default=15.0,
        description=(
            "Per-sub-request timeout for POST /api/batch-jobs/load (api/batch_dispatch.py, "
            "#18765). A sub-request that exceeds it reports 504 in its own result slot; the "
            "rest of the batch is unaffected. Clamped to 1..120."
        ),
        component="backend",
        range=(1.0, 120.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BATCH_LOAD_CONCURRENCY",
        type=int,
        default=5,
        description=(
            "How many sub-requests of one POST /api/batch-jobs/load call run at once "
            "(api/batch_dispatch.py, #18765). The batch as a whole is bounded by "
            "ceil(max_requests / concurrency) * per-sub-request timeout. Clamped to 1..20."
        ),
        component="backend",
        range=(1, 20),
    )
)

register_env_var(
    EnvVarSpec(
        name="PR_CONFLICT_GATE_MAX_ATTEMPTS",
        type=int,
        default=8,
        description=(
            "How many times the PR merge-conflict gate reads a PR whose mergeable state "
            "GitHub reports as unknown before reporting it pending; clamped to 1..10 (#19769)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="PR_CONFLICT_GATE_BACKOFF_SECONDS",
        type=float,
        default=5.0,
        description=(
            "Initial seconds the PR merge-conflict gate waits between reads of an unknown "
            "mergeable state; doubles each retry, clamped to 0..60 (#19769)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="PR_CONFLICT_GATE_RUN_BUDGET_SECONDS",
        type=float,
        default=720.0,
        description=(
            "Wall-clock seconds one PR merge-conflict gate run may take, from before the PR listing "
            "to the last status; clamped to 60..780 to stay inside the job's 900 s timeout (#20573)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROUTING_LLM_TIMEOUT_SECONDS",
        type=float,
        default=8.0,
        range=(0.1, 600.0),
        description=(
            "Seconds the agent router's LLM call may take before it gives up and uses pattern "
            "routing instead (agents/agent_orchestration/routing_validation.py, #19649). "
            "Lower fails over sooner; higher waits longer for a decision that costs a model call."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_TASK_MAX_TOKENS_CAP",
        type=int,
        default=4096,
        range=(1, 1000000),
        description=(
            "Ceiling on the max_tokens an llm_chat_completion task payload may request "
            "(task_handlers/llm_handlers.py, #19649); a larger request is capped, not refused."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BATCH_JOB_CAS_ATTEMPTS",
        type=int,
        default=5,
        range=(1, 50),
        description=(
            "Attempts a batch-job status transition makes before giving up on a record that keeps "
            "changing under it (services/batch_job_store.py, #18751). Clamped to 1..50."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_SIMILAR_MAX_LIMIT",
        type=int,
        default=50,
        range=(1, 500),
        description=(
            "Ceiling on ?limit= for GET /api/knowledge_base/documents/{id}/similar "
            "(api/knowledge_suggestions.py, #18751). Clamped to 1..500."
        ),
        component="kb",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_SIMILAR_DEFAULT_LIMIT",
        type=int,
        default=5,
        description=(
            "Default ?limit= for the similar-documents route (api/knowledge_suggestions.py, #18751). "
            "Clamped to 1..AUTOBOT_KB_SIMILAR_MAX_LIMIT."
        ),
        range=(1, 500),
        component="kb",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_SIMILAR_OVERFETCH_FACTOR",
        type=int,
        default=4,
        range=(1, 20),
        description=(
            "Hits the similar-documents route fetches per result wanted, so dropped self and "
            "unreadable hits do not shorten the result (api/knowledge_suggestions.py, #18751). "
            "Clamped to 1..20."
        ),
        component="kb",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_SIMILAR_MAX_FETCH",
        type=int,
        default=200,
        range=(2, 1000),
        description=(
            "Cap on hits the similar-documents route fetches (api/knowledge_suggestions.py, "
            "#18751). Clamped to 2..1000."
        ),
        component="kb",
    )
)
