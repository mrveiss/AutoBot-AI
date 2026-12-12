# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC (agent orchestration) AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` rather than added inline (#13099) — that
file was already at its grandfathered file-size ceiling (#14236) with no
slack, so a same-file addition would have required raising the ceiling,
which the ratchet forbids. ``AUTOBOT_LLC_H2A_BRIEF_CACHE_TTL`` moved here
from its previous inline registration at the same time, so every LLC var
lives in one place instead of being split by accident of when it was added.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared import env_registry

# Module-qualified rather than `from ... import EnvVarSpec, register_env_var`
# (#16284 review): the bare-name form reproduced the same import lines and the
# same `register_env_var(\n    EnvVarSpec(` opening as every sibling
# registration module, which the duplication guard counts across each pair of
# them regardless of which one was added most recently.
env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_H2A_BRIEF_CACHE_TTL",
        type=int,
        default=86400,
        description=(
            "Cache lifetime in seconds for a human-to-agent handoff brief (llc/services/handoff.py). One day."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_FIRST_OUTPUT_DEADLINE_SECONDS",
        type=int,
        default=120,
        description=(
            "Seconds after a Company OS CLI agent spawns before its output file must have "
            "received at least one byte, or the run is killed as stalled (GH#13099). "
            "The Claude Code and Copilot CLIs both emit their first JSONL line within "
            "a few seconds of a cold start; 120s is generous headroom for that before "
            "'nothing yet' means a hung dispatch rather than a slow one."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_STALL_DEADLINE_SECONDS",
        type=int,
        default=600,
        description=(
            "Seconds of silence in a Company OS CLI agent's output file, after its first "
            "byte, before the run is killed as stalled rather than left to burn out "
            "the full run timeout (GH#13099). Both CLIs stream output line-buffered, "
            "so a healthy run keeps producing it; the one legitimate quiet stretch is "
            "a single long tool call (a build, a test suite), which 600s (10 min) "
            "outlasts without a false positive."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_DEFAULT_HEARTBEAT_CRON",
        type=str,
        default="* * * * *",
        description=(
            "Cron a hired Company OS agent wakes on when the hire request does not name one "
            "(#15907, owner ruling 2026-09-28). The scheduler's gate is "
            "heartbeat_enabled = true AND heartbeat_cron IS NOT NULL, and this field "
            "previously defaulted to NULL, so an agent hired with the flag set and no "
            "cron was never scheduled -- the flag said yes and the column the "
            "scheduler reads said nothing. One minute is affordable because #17726's "
            "idle short-circuit returns before creating a run when the agent's queue "
            "is empty; without that it would be 1,440 full invocations per agent per "
            "day. heartbeat_enabled still defaults false, so a cadence is not an opt-in."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_HEARTBEAT_IDLE_WAKE_TTL_SECONDS",
        type=float,
        default=604800.0,
        description=(
            "How long the per-agent idle-wake counter and last-idle-wake timestamp are "
            "kept in Redis (#17726). A short-circuited wake writes no llc_heartbeat_runs "
            "row, so these two keys are the only evidence it happened -- without them "
            "'the queue was empty' and 'the scheduler is dead' are the same observation. "
            "A week outlasts any plausible investigation into a quiet agent. A Redis hash "
            "field cannot expire on its own, so the TTL is reapplied to the whole key on "
            "each write."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_BUDGET_REFUSAL_DEDUP_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "How long the de-duplication mark of a budget-refused dispatch is kept in Redis (#21212). "
            "One budget.dispatch_refused activity row is written per exhaustion episode; a long episode "
            "is restated after this many seconds. Minimum 1."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_BUDGET_REFUSAL_CLAIM_TTL_SECONDS",
        type=int,
        default=60,
        description=(
            "How long the short claim on a budget-refused dispatch episode is held in Redis before its "
            "activity row is committed (#21304). Concurrent wakes cannot both claim it; a crash before the "
            "commit loses the record only this long. The commit extends the mark to the dedup TTL. "
            "Must exceed the worst-case commit time: a commit that outlasts it lets a concurrent wake claim "
            "and write a duplicate row, and lowering the value widens that window. "
            "Minimum 1, capped at the dedup TTL."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_SCHEDULE_RECONCILE_INTERVAL_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Seconds between passes that put a heartbeat-enabled agent or an active routine "
            "back on the heartbeat schedule when it is missing (#20117). A pass is the longest "
            "a member lost between a poller's claim and its re-add stays lost; each restore is "
            "logged. Agents that are paused, terminated or heartbeat-disabled, and routines that "
            "are not active, are left off. Floored at 5 seconds, because each pass reads the "
            "agent and routine tables."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_RECOVERY_LEASE_ATTEMPTS",
        type=int,
        default=6,
        description=(
            "How many times startup recovery of interrupted agent runs asks for its leader lease while "
            "Redis gives no answer (#19601). A definite answer, including another worker holding the "
            "lease, ends the wait at once; only silence is retried. The default spans the lease TTL, so a"
            " worker that finds Redis down at boot still recovers once it is back. After the last attempt"
            " recovery is skipped and the liveness monitor is the backstop."
        ),
        component="orchestrator",
        range=(1, 60),
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_RECOVERY_LEASE_RETRY_SECONDS",
        type=int,
        default=5,
        description=(
            "Seconds between two asks for the startup-recovery leader lease while Redis gives no answer "
            "(#19601). Recovery runs in the background-services phase, so waiting never delays the app "
            "becoming ready."
        ),
        component="orchestrator",
        range=(1, 60),
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_DISPOSAL_EXECUTION_WINDOW_DAYS",
        type=float,
        default=7.0,
        description=(
            "How many days an approved workspace-disposal proposal stays executable (#17738). "
            "An executed proposal keeps status APPROVED -- execution is recorded in its context, "
            "not in the status -- so without a window the hourly sweep re-read its entire "
            "approval history for ever, growing without bound. A time bound also stops a "
            "decision approved months ago being executed against a workspace whose branch and "
            "landedness have moved on since a human looked at it. Aged-out approvals are skipped, "
            "never marked EXPIRED: an unattended change to a human's decision record is what the "
            "propose-then-approve design exists to prevent. Floored at 1 day, because 0 would "
            "place every decision outside the window and disable the sweep silently."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS",
        type=int,
        default=3600,
        description=(
            "Seconds a file with no database row must sit in the attachment staging directory before "
            "the attachment file sweep moves it to the quarantine subdirectory (#19756). A staged file "
            "whose row exists is committed content and is published at the next sweep whatever its age. "
            "Nothing is deleted: quarantined files stay until a person decides. Only the staging "
            "directory is ever touched. Floored at 300 seconds so a slow upload still in flight is "
            "never mistaken for an abandoned one."
        ),
        range=(300, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds between runs of the attachment file sweep (#19756), which retries removals "
            "recorded in the attachment deletion outbox until the file is gone and settles stale "
            "staging files. Floored at 30 seconds."
        ),
        range=(30, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS",
        type=int,
        default=10,
        description=(
            "Failed attempts after which an attachment file-deletion outbox entry is marked stuck "
            "(#19756). A stuck entry stays in the table with its last error, is skipped by the sweep "
            "so it cannot starve newer entries, and is counted in the sweep result and log."
        ),
        range=(1, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_ORPHAN_LISTED_MAX",
        type=int,
        default=200,
        description=(
            "Orphan attachment files named in one approval proposal (#20160); the full count is always "
            "reported. Floored at 1."
        ),
        range=(1, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS",
        type=int,
        default=30,
        description=(
            "Days a rejected orphan-attachment-file proposal suppresses a new one for the same file set "
            "(#20160). Floored at 1."
        ),
        range=(1, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES",
        type=int,
        default=200000,
        description=("Most files one orphan-attachment-file scan examines per sweep tick (#20160). Floored at 1."),
        range=(1, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds an attachment file-deletion outbox entry waits after a failed attempt before "
            "it is retried (#19756). Floored at 30 seconds."
        ),
        range=(30, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_ROOT_ID",
        type=str,
        default="",
        description=(
            "Identity of the attachment storage this node owns (#19756). Every outbox row records the "
            "identity of the node that deleted it, and a node only removes files for its own identity: "
            "a missing file on a node that does not own the storage proves nothing. Empty derives the "
            "identity from the host name and the storage root path. Set the same value on every node "
            "that mounts one shared volume, or entries written by one will never be drained by the other."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_VOICE_REFERENCE_MAX_SECONDS",
        type=float,
        default=120.0,
        description=(
            "Longest reference audio, in seconds, kept when a new voice is created; ffmpeg cuts the decoded "
            "output there, so a decompression bomb cannot outlive the request. Must be positive and finite, "
            "else the default is used (media/audio/reference_wav.py, #18477)."
        ),
        component="voice",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_COMPANY_OS_WORKFLOW_PLANNER_APPROVAL_WAIT_SECONDS",
        type=int,
        default=86400,
        description=(
            "How long an AI sub-step waits for a person's approval before the timeout transition of the workflow "
            "a Workflow Plan converts into is taken, for an approval policy with a wait limit. The plan names "
            "the policy, never the number (llc/services/company_os/plan_convert.py, #19936)."
        ),
        range=(1, 31536000),
        component="llc",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_TRIGGER_SECRET_AUDIT_SCHEDULE",
        type=str,
        default="25 3 * * *",
        description=(
            "5-field cron ('m h dom mon dow') for the audit that proposes a human review of webhook "
            "trigger secrets still stored in plaintext (#19759). It files at most one pending "
            "approval per set of trigger ids and rewrites nothing. Default daily at 03:25 UTC. "
            "A malformed value falls back to the daily 03:00 UTC schedule with a warning."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_TRIGGER_SECRET_AUDIT_REJECTION_DAYS",
        type=float,
        default=30.0,
        description=(
            "Days a rejected plaintext-webhook-secret proposal keeps suppressing a new proposal for the "
            "same (or a subset of its) trigger ids (#19759), so a human's rejection is not refiled on "
            "every audit run. Floored at 1 day."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_HIERARCHY_VIOLATIONS_LIMIT",
        type=int,
        default=500,
        description=(
            "Most work-item hierarchy violations one report returns (#20936). The limit is applied in the "
            "database query; the response sets truncated when more rows break the rules than are returned."
        ),
        range=(1, 5000),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_NOTIFICATION_ROUTER_LOCK_TTL_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds the notification router's single-instance lock lives without a renewal (#21456). The "
            "worker holding it renews it every third of this period; every other started worker tries to take "
            "it at the same interval, so once the lock has lapsed (holder gone, Redis flushed or failed over) "
            "another worker takes over routing within one interval."
        ),
        range=(3, 3600),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_BUDGET_INGEST_RETRY_ATTEMPTS",
        type=int,
        default=5,
        description=(
            "How many times the native adapter retries a cost ingest whose idempotency key is still being "
            "charged by another caller before it logs an error with the run id (llc/services/budget_idempotency.py, "
            "#21332)."
        ),
        component="backend",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_BUDGET_INGEST_RETRY_DELAY_SECONDS",
        type=float,
        default=0.5,
        description=(
            "Base delay, in seconds, between retries of an in-flight cost ingest; doubles each attempt "
            "(llc/services/budget_idempotency.py, #21332)."
        ),
        component="backend",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_BUDGET_INGEST_RETRY_MAX_DELAY_SECONDS",
        type=float,
        default=10.0,
        description=(
            "Cap, in seconds, on any single sleep between retries of an in-flight cost ingest, so the doubling "
            "backoff stays bounded (llc/services/budget_idempotency.py, #21332)."
        ),
        component="backend",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_CAPABILITY_AUDIT_SCHEDULE",
        type=str,
        default="40 3 * * *",
        description=(
            "5-field cron ('m h dom mon dow') for the daily agent capability-manifest consistency audit "
            "(#22271). Findings are logged and returned as the task result. Default daily at 03:40 UTC. "
            "A malformed value falls back to the daily 03:00 UTC schedule with a warning."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_SERVICE_HEALTH_PROBE_INTERVAL_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds between live probes of every registered service's health endpoint (#22273). Each "
            "probe updates the registry's last_check and failure_count and stores a snapshot in Redis "
            "for other planes to read. Values below 10 are raised to 10."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_SPRINT_SUMMARY_CLAIM_TTL_SECONDS",
        type=int,
        default=1800,
        description=(
            "Seconds a closed sprint's KB summary run holds its per-sprint claim (#20209), which keeps the hourly"
            " re-run and a still-running first summary from overlapping. Must exceed the longest a summary can run (the"
            " summarizer's LLM call times out at 60 s by default). The claim also expires on its own if the holder"
            " dies."
        ),
        range=(60, 86400),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_USER_EMAIL_AUDIT_SCHEDULE",
        type=str,
        default="40 3 * * 0",
        description=(
            "5-field cron ('m h dom mon dow') for the audit that proposes a human-approved rewrite of "
            "user emails stored in a form that differs from their normalised form (#18395, #17038). It "
            "files at most one pending approval and writes no user row. Default weekly, Sunday 03:40 UTC."
        ),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_SPRINT_SUMMARY_RERUN_BATCH_SIZE",
        type=int,
        default=20,
        description=(
            "Most closed sprints the hourly summary re-run scan re-checks per run (#20209), and most past-window "
            "sprints it reports in the log."
        ),
        range=(1, 500),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_USER_EMAIL_AUDIT_BATCH_SIZE",
        type=int,
        default=500,
        description=("Users read per query by the legacy-email audit (#18395), scanned in id order. Floored at 50."),
        range=(50, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_LLC_SPRINT_SUMMARY_RERUN_LOOKBACK_DAYS",
        type=int,
        default=30,
        description=(
            "How many days after its close a sprint with no KB summary is still re-run by the hourly scan "
            "(#20209). Older ones are only logged as a warning."
        ),
        range=(1, 365),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_USER_EMAIL_AUDIT_LISTED_MAX",
        type=int,
        default=200,
        description=(
            "Most user ids the legacy-email proposal lists (#18395). The count is always exact; only the "
            "ids an approval may rewrite are capped, so a larger set is approved and rewritten in rounds. "
            "Floored at 1."
        ),
        range=(1, None),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_USER_EMAIL_SLM_TIMEOUT_S",
        type=int,
        default=60,
        description=(
            "Seconds the backend waits on each call to the SLM legacy-email list and rewrite endpoints "
            "(#18395). Clamped to 5-600."
        ),
        range=(5, 600),
        component="orchestrator",
    )
)

env_registry.register_env_var(
    env_registry.EnvVarSpec(
        name="AUTOBOT_USER_EMAIL_REWRITE_MAX_IDS",
        type=int,
        default=500,
        description=(
            "Most user ids one SLM legacy-email rewrite request may carry (#18395). Larger approved sets "
            "are rewritten in rounds. Floored at 1."
        ),
        range=(1, None),
        component="slm",
    )
)
