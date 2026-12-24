# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Agent-loop / agent-orchestration AUTOBOT_* environment variable registrations.

New sibling module (#15710), following the pattern ``env_registry_slm.py``'s
docstring records: ``env_registry.py`` is closed to new entries -- it sits at
its grandfathered file-size ceiling (#14236) with no slack, so a variable
that needs registering goes in its own per-component module instead of
raising that ceiling.

These fourteen were read through a bare ``int(os.environ.get(...))`` /
``float(os.environ.get(...))`` cast until #15710 converted each to
``autobot_shared.env_utils``'s ``env_int``/``env_float`` -- crash-safe, but
still unregistered, because ``check_env_var_registry.py`` derives its reader
set from ``os.getenv`` and the ``env_utils`` helper names, and had never
seen ``os.environ.get`` either. Converting made them visible to that
checker for the first time; this module is what answers it.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_A2A_CAPABILITY_TTL",
        type=int,
        default=300,
        description=(
            "How long a fetched remote A2A capability descriptor is cached "
            "before the next check re-fetches it. Raising it reduces repeated "
            "cross-agent capability lookups; lowering it makes a capability "
            "change on the remote side (e.g. a tool removed) visible sooner "
            "(a2a/capability_verifier.py)."
        ),
        component="a2a",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_PRESENCE_TTL_SECONDS",
        type=float,
        default=90.0,
        description=(
            "Seconds an agent's live-presence entry survives with no further "
            "heartbeat before `list_live()` treats it as gone. Raising it "
            "tolerates a longer gap between reports before an agent is "
            "reported offline; lowering it detects a crashed/partitioned "
            "agent sooner, at the cost of a busier reporter needing to "
            "report more often (protocols/agent_presence.py, #16947)."
        ),
        component="agents",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IDLE_NOTICE_TIMEOUT_SECONDS",
        type=float,
        default=300.0,
        description=(
            "Bound on `wait_for_idle()`'s one-shot subscription (#16949): how "
            "long it waits for a peer to go idle before raising "
            "`IdleWaitExpiredError` instead of waiting forever. Raising it "
            "tolerates a longer-running peer before giving up; lowering it "
            "fails a stuck wait sooner (protocols/idle_notice.py)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_PRESENCE_SYNC_INTERVAL_SECONDS",
        type=float,
        default=30.0,
        description=(
            "How often the background task re-runs every kind's presence "
            "adapter (#16965) -- kept comfortably under "
            "`AUTOBOT_AGENT_PRESENCE_TTL_SECONDS` so an entry never goes "
            "stale between sweeps. Raising it means a status change (busy, "
            "gone) takes longer to show up in `list_live()`; lowering it "
            "polls the DB/health-registry/session-manager sources more "
            "often (initialization/agent_presence_sync.py)."
        ),
        component="agents",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RUN_CHECKPOINT_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "TTL, in seconds, for a run's durable progress checkpoint in "
            "Redis (GH#11175). Raising it lets a crashed/restarted run resume "
            "from a checkpoint over a longer window; lowering it expires "
            "stale checkpoints sooner (agent_loop/loop.py)."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ASK_HUMAN_TIMEOUT_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds the agent loop suspends waiting for a human to answer "
            "an ask-human question before escalating past it (#10553). "
            "Raising it gives a human longer to respond; lowering it "
            "escalates sooner, risking a question no one had time to see "
            "(agent_loop/types.py)."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_TASK_TYPE_KEYS_PER_TENANT",
        type=int,
        default=64,
        description=(
            "Per-tenant cap on distinct task_type keys the pattern learner "
            "tracks in Redis, beyond the known-vocabulary allowlist (GH#11534). "
            "Raising it tolerates more distinct task types per tenant before "
            "capping; lowering it bounds Redis key growth more tightly "
            "against a runaway integration (agents/task_pattern_learner.py)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STRATEGY_HISTORY_MAX",
        type=int,
        default=10,
        description=(
            "Bounded per-key revision history the pattern learner keeps for "
            "a learned strategy, so a bad synthesized/imported one can be "
            "rolled back (GH#11534). Raising it keeps more prior revisions "
            "available to roll back to; lowering it keeps fewer, saving "
            "Redis space (agents/task_pattern_learner.py)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SELF_IMPROVEMENT_MAX_CONCURRENCY",
        type=int,
        default=2,
        description=(
            "Maximum concurrent background self-improvement (judge-LLM) "
            "tasks the workflow runner allows (#11014). Raising it lets more "
            "workflow completions trigger learning concurrently; lowering it "
            "bounds concurrent judge-LLM load more tightly "
            "(orchestration/workflow_runner.py)."
        ),
        component="orchestration",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KNOWLEDGE_EXPORT_MIN_CONFIDENCE",
        type=float,
        default=0.8,
        description=(
            "Minimum confidence score a learned failure pattern must have to "
            "be included in a governance knowledge export. Raising it "
            "exports only higher-confidence patterns; lowering it includes "
            "more, less-certain ones (api/agents_self_improvement.py)."
        ),
        component="self_improvement",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KNOWLEDGE_EXPORT_PATTERN_LIMIT",
        type=int,
        default=500,
        description=(
            "Maximum number of failure patterns scanned when building a "
            "governance knowledge export (GH#11179). Raising it scans more "
            "patterns before truncating; lowering it risks silently omitting "
            "patterns beyond the limit (api/agents_self_improvement.py)."
        ),
        component="self_improvement",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LEARNED_TEMPLATE_MAX",
        type=int,
        default=500,
        description=(
            "Maximum characters kept from untrusted imported free-text when "
            "importing a reviewer-curated learned strategy (#11060). Raising "
            "it preserves more of a long imported template; lowering it "
            "truncates more aggressively, reducing how much unsanitized text "
            "is retained (api/agents_self_improvement.py)."
        ),
        component="self_improvement",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RANKING_ALPHA",
        type=float,
        default=1.0,
        description=(
            "Multiplicative weight applied to the runtime_risk boost when "
            "ranking anti-pattern findings (0 disables the boost; 1.0 lets a "
            "fully-risky file double its effective score). Raising it "
            "weights runtime risk more heavily in the ranking; lowering it "
            "toward 0 weights it less (code_analysis/src/anti_pattern_detector.py)."
        ),
        component="code_analysis",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RISK_K",
        type=float,
        default=5.0,
        description=(
            "Decay constant controlling how steeply a file's runtime_risk "
            "score saturates toward 1 as its raw risk grows (a file at "
            "raw_risk == K scores about 0.63). Raising it makes the score "
            "saturate more slowly; lowering it saturates faster "
            "(code_analysis/src/runtime_risk.py)."
        ),
        component="code_analysis",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_FALLBACK_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Maximum model-level fallback attempts the coordinator makes "
            "after a quota/rate-limit exhaustion before giving up. Raising it "
            "tries more fallback models before failing; lowering it gives up "
            "sooner, failing faster but with less fallback coverage "
            "(llm_shared/model_fallback_coordinator.py)."
        ),
        component="llm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXTRACT_MAX_RETRIES",
        type=int,
        default=3,
        description=(
            "Maximum LLM call attempts a structured-extraction request makes "
            "before raising ExtractionError. Raising it tolerates more "
            "transient failures before giving up; lowering it fails faster "
            "but is less tolerant of a flaky provider (llm_shared/structured_ops.py)."
        ),
        component="llm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EXTRACT_CHUNK_THRESHOLD",
        type=int,
        default=8000,
        description=(
            "Character-count threshold above which structured-extraction "
            "input is auto-chunked before an LLM call. Raising it sends "
            "larger inputs in a single call; lowering it chunks sooner, "
            "trading more calls for a smaller per-call context "
            "(llm_shared/structured_ops.py)."
        ),
        component="llm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEV_LOOP_ACTION_LOG_TTL_S",
        type=int,
        default=604800,
        description=(
            "How long one issue's dev-loop action history survives in the claim registry "
            "(#17091). Long enough to answer 'why did the loop stop on this issue' after a "
            "weekend; the floor keeps an hour of history at minimum, the ceiling bounds an "
            "abandoned issue's entries at a month."
        ),
        component="orchestration",
        range=(3600, 2592000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEV_LOOP_ACTION_LOG_MAX",
        type=int,
        default=200,
        description=(
            "Dev-loop action entries kept per issue (#17091). The list is trimmed to the most "
            "recent, so an issue the loop retries many times cannot crowd every other issue's "
            "history out of Redis memory."
        ),
        component="orchestration",
        range=(10, 5000),
    )
)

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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_BASE_REF",
        type=str,
        default="origin/main",
        description=(
            "Ref that new task workspaces branch from (#15938). Distinct from "
            "AUTOBOT_GIT_BRANCH, which records the branch the running instance was "
            "built from: one describes this deployment, the other where new work starts."
        ),
        component="orchestration",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_COMMAND_TIMEOUT_S",
        type=int,
        default=30,
        description=(
            "Seconds an agent-terminal command may run before it is cancelled and reported as "
            "timed out (#17074). A command that finishes sooner returns as soon as its exit code "
            "appears, so this bounds only long or stuck commands. Raising it lets long builds "
            "finish; lowering it cancels them sooner (services/agent_terminal/command_executor.py)."
        ),
        component="agents",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_COMM_REGISTRATION_TTL_SECONDS",
        type=int,
        default=90,
        description=(
            "Seconds an agent stays reachable on the Redis peer channel after its last refresh. "
            "The protocol's heartbeat (30 s) refreshes it, so an agent that died without closing its channel "
            "stops receiving messages after three missed beats, rather than leaving them in an inbox no one reads "
            "(protocols/agent_channels.py, #16986)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OVERSEER_COMMAND_TIMEOUT_S",
        type=int,
        default=60,
        description=(
            "Seconds an overseer step command may run in the user's terminal before it is "
            "interrupted and reported as timed out (#17078). A step that finishes sooner returns "
            "as soon as its exit code appears (agents/overseer/step_executor_agent.py)."
        ),
        component="agents",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_COMM_INBOX_MAX_LENGTH",
        type=int,
        default=1000,
        description=(
            "Most messages an agent's Redis peer inbox holds, and most inbound messages waiting in memory for a h"
            "andler slot. Beyond it the oldest (inbox) or newest (in memory) are dropped and logged, so a flood c"
            "annot grow either without bound (protocols/agent_channels.py, #16986)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_COMM_INBOX_TTL_SECONDS",
        type=int,
        default=3600,
        description=(
            "Seconds an agent's Redis peer inbox survives after its last write, so an inbox whose owner never ret"
            "urns is reclaimed (protocols/agent_channels.py, #16986)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_COMM_MAX_INFLIGHT_HANDLERS",
        type=int,
        default=32,
        description=(
            "Most inbound peer messages one agent handles at once. More wait in a bounded backlog; a reply to the"
            " agent's own request is never held behind them (protocols/agent_communication.py, #16986)."
        ),
        component="agents",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_JUDGE_FAIL_CLOSED",
        type=bool,
        default=False,
        description=(
            "When true, a workflow step whose LLM judgment could not be read is HELD instead of approved. Default"
            " false keeps #1464's fail-open posture; either way the evaluation result carries judge_available and"
            " a degradation code, and the outcome is counted (judges/__init__.py, #17307)."
        ),
        component="judges",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_LOAD_RETRY_SECONDS",
        type=float,
        default=60.0,
        description=(
            "How long the shared Whisper loader waits after a FAILED model load "
            "before trying again. A transient failure no longer disables local "
            "transcription for the life of the process; an integrity failure is "
            "never retried (media/audio/pipeline.py)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WHISPER_DEVICE",
        type=str,
        default="auto",
        description=(
            "Where the shared Whisper pipeline runs: 'auto' (default; CUDA with "
            "float16 when available, else CPU fp32) or 'cpu' (always CPU fp32). "
            "Any other value logs a warning and uses cpu. "
            "Used by both /voice/transcribe and the multimodal audio path "
            "(media/audio/pipeline.py)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FFMPEG_TIMEOUT_SECONDS",
        type=float,
        default=300.0,
        description=(
            "Longest ffmpeg may go without its output file changing before it is killed and reaped. It is a "
            "stall limit, not a total one: a long file takes as long as it needs, a hung or hostile one cannot "
            "hold a worker forever. ffprobe writes no file, so for it this bounds one probe "
            "(media/audio/ffmpeg_service.py, #23731)."
        ),
        component="voice",
    )
)

from autobot_shared import env_registry_agent_tools  # noqa: E402,F401 -- registers #19729 vars; see its docstring
from autobot_shared import env_registry_ledger  # noqa: E402,F401 -- registers #18391 vars; see its docstring
