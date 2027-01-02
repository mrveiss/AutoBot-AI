# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Codebase-analytics AUTOBOT_* environment variables (added with #18013; sibling rationale recorded per #18571).

A new ``env_registry_<component>.py`` sibling rather than an addition to
``env_registry_backend.py``, which sat 5 lines under the 600-line ceiling.
Importing this module is what registers them, so ``env_registry`` imports it
for its side effect.
"""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRACE_OUTPUT_MAX_CHARS",
        type=int,
        default=2000,
        description="Characters of one tool result kept in a chat session trace (session_trace.py, #19963).",
        component="backend",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DUPLICATE_ORPHAN_LEASE_SECONDS",
        type=float,
        default=300.0,
        description=(
            "How long an abandoned duplicate scan may keep the single-flight lock after it "
            "was told to stop. Past this the lock is treated as leaked and replaced, so a "
            "scan thread that never exits cannot decline every later call (#18013)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DUPLICATE_BACKGROUND_TIMEOUT_SECONDS",
        type=float,
        default=3600.0,
        description=(
            "Upper bound for a duplicate scan run by the background (Celery) task. Not the "
            "request deadline: the queued path exists to escape it (#18067)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DUPLICATE_MAX_RETURNED",
        type=int,
        default=5000,
        description=(
            "Maximum duplicate clusters a scan RETURNS (0 = unlimited). The count and the statistics always "
            "describe every cluster found; the analysis reports `truncated` when the list is shorter (#18067)."
        ),
        component="backend",
    )
)

# --- indexing subprocess watchdog (#18057) ------------------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INDEXING_ABANDON_GRACE_SECONDS",
        type=int,
        default=300,
        description="Slack past the progress window or the hard timeout before a running indexing run reads as gone.",
        component="analytics",
        range=(30, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INDEXING_HARD_TIMEOUT",
        type=int,
        default=86400,
        description="Absolute maximum of one indexing run, in seconds; a run that stops reporting ends long before.",
        component="analytics",
        range=(60, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INDEXING_PROGRESS_TIMEOUT",
        type=int,
        default=300,
        description="Seconds a codebase indexing subprocess may show no progress before it is killed.",
        component="analytics",
        range=(30, 14400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INDEXING_WATCHDOG_INTERVAL",
        type=int,
        default=30,
        description="Seconds between the indexing watchdog's progress checks.",
        component="analytics",
        range=(1, 300),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INDEXING_MIN_WRITE_RATE",
        type=int,
        default=5,
        description="Slowest vector-store write speed, in items per second, one indexing write is sized for (#18055).",
        component="analytics",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INDEX_RUN_TIMEOUT_SECONDS",
        type=float,
        default=180.0,
        description="Seconds the code-index subprocess may run before the analytics run reports it timed out (#18056).",
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MODEL_PULL_TIMEOUT_SECONDS",
        type=float,
        default=1800.0,
        description=(
            "Seconds one `ollama pull` may run in the model optimizer before it is reported timed out (#18056)."
        ),
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MODEL_LIST_CACHE_TTL_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds the model manager keeps the merged provider model list in Redis; short so a model "
            "an account gains or loses shows up quickly (services/model_manager_service.py, #22896)."
        ),
        component="analytics",
        range=(1, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_FEED_RECORDS",
        type=int,
        default=20,
        description="Task records read per agent for the Agent Activity feeds (agent_activity_feed.py, #21270).",
        component="analytics",
        range=(1, 200),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_FEED_MAX_AGENTS",
        type=int,
        default=200,
        description="Agents whose activity feed one /agents/status call reads; the rest report not-measured (#21270).",
        component="analytics",
        range=(1, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_TOOL_MAX_ITEMS",
        type=int,
        default=200,
        description=(
            "Entries kept per list in one code.* MCP tool response (code_graph_tools.py, #21327); "
            "the rest are counted in the response's omitted field."
        ),
        component="backend",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CALL_GRAPH_SUMMARY_TTL",
        type=int,
        default=2592000,
        description=(
            "Seconds the persisted per-source call-graph summary (#20945) is kept after the last build. Unlike the "
            "5-minute call-graph cache it outlives it, so the knowledge graph can report a codebase's size without "
            "rebuilding the graph; a rebuild overwrites it. Clamped to 3600-7776000."
        ),
        component="analytics",
        range=(3600, 7776000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_API_CALL_PATTERNS_MAX",
        type=int,
        default=10000,
        description=(
            "Most recent API calls the in-process analytics state keeps (analytics_controller.py). Older calls drop "
            "off; the persisted copy in Redis is trimmed to the same count (#21684)."
        ),
        component="analytics",
        range=(100, 1000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BUG_PREDICTION_MAX_PATTERN_LENGTH",
        type=int,
        default=128,
        description=(
            "Longest include_pattern (characters) the bug-prediction routes accept before it reaches the file walk "
            "(#18030); a longer one is refused with 422."
        ),
        component="analytics",
        range=(1, 1024),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_REALTIME_ABANDONED_SESSION_SECONDS",
        type=int,
        default=7200,
        description=(
            "How long a realtime voice session that never ended (a dropped connection) stays in the in-memory "
            "session map before it is evicted (voice_realtime_telemetry.py, #21678). Never effective below "
            "AUTOBOT_VOICE_REALTIME_MAX_SECONDS plus a 300 s margin. Finished sessions are released at once."
        ),
        component="voice",
        range=(60, 604800),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VOICE_REALTIME_CALL_SWEEP_SECONDS",
        type=float,
        default=5.0,
        description=(
            "How often each backend worker looks for realtime voice calls that have reached their time limit and "
            "ends them (voice_realtime_calls.py)."
        ),
        component="voice",
        range=(1.0, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INTEL_ANALYSIS_TTL_SECONDS",
        type=int,
        default=2592000,
        description=(
            "How long a stored code-intelligence analysis record is kept before it expires "
            "(code_intelligence_analysis_store.py, #18748)."
        ),
        component="analytics",
        range=(60, 31536000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INTEL_ANALYSIS_MAX_RECORDS",
        type=int,
        default=500,
        description=(
            "Most code-intelligence analysis records kept at once; the oldest are dropped past this "
            "(code_intelligence_analysis_store.py, #18748)."
        ),
        component="analytics",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INTEL_ANALYSIS_MAX_CODE_CHARS",
        type=int,
        default=200000,
        description=(
            "Longest code snippet (characters) kept in a stored code-intelligence analysis record; "
            "longer code is truncated in the stored copy only, the analysis itself sees all of it "
            "(code_intelligence_analysis_store.py, #18748)."
        ),
        component="analytics",
        range=(1, 5000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INTEL_ANALYSIS_MAX_FILENAME_CHARS",
        type=int,
        default=256,
        description=(
            "Longest filename (characters) a code-intelligence analysis request may carry; never below 6, the "
            "length of the stored name inline (code_intelligence_analysis_store.py, #18748)."
        ),
        component="analytics",
        range=(6, 1024),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BUG_PREDICTOR_CACHE_SIZE",
        type=int,
        default=8,
        description=(
            "How many scan roots keep a bug predictor in the scan-time LRU cache "
            "(api/codebase_analytics/bug_prediction_scope.py, #22133). One predictor per source checkout, so a "
            "scan fans out over many files of one root without re-reading its git history. A blank or "
            "malformed value falls back to the default; minimum 1."
        ),
        component="analytics",
        range=(1, None),
    )
)

# Short on purpose: the running job refreshes its claim every third of this, so a claim left by
# a crashed or restarted worker expires within it instead of blocking the source for a day.
INDEX_CLAIM_TTL_DEFAULT_S = 120

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S",
        type=int,
        default=INDEX_CLAIM_TTL_DEFAULT_S,
        description=(
            "Seconds a per-source run claim on a codebase index job lives in "
            "Redis, and how recent a job's last sign of life must be to count as running. Minimum 1. The "
            "running job renews the claim every third of this (0.33 s at the minimum, so even a 1 s claim is "
            "renewed twice before it lapses); a claim left by a crashed worker expires within it. A run whose "
            "claim another task took over is superseded and is never revived by a renewal (#22435). Read by "
            "api/codebase_analytics/index_dedup.py (#23018)."
        ),
        component="analytics",
        range=(1, None),
    )
)

# A Chroma write cannot be recalled once started, so a replacement claim waits for the old owner's marked
# in-flight writes. The mark outlives the write only through its owner's refresh, and lapses on its own if
# the owner process dies (its write threads die with it).
INDEX_WRITE_INFLIGHT_TTL_DEFAULT_S = 60

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_WRITE_INFLIGHT_TTL_S",
        type=int,
        default=INDEX_WRITE_INFLIGHT_TTL_DEFAULT_S,
        description=(
            "Seconds the in-flight mark of one ChromaDB write of a codebase or code-graph index run lives in "
            "Redis. The writing run renews it every third of this while the write is still running and removes "
            "it when the write settles; a new claim on the source is refused while any mark is live, so a "
            "replacement run never writes beside a former holder's outstanding request (#22435). A mark left by "
            "a dead process lapses within it. Minimum 1. Read by api/codebase_analytics/index_fence.py."
        ),
        component="analytics",
        range=(1, None),
    )
)

# A write that hangs would otherwise renew its mark for as long as its process lives and keep the source refused.
INDEX_WRITE_INFLIGHT_MAX_DEFAULT_S = 1800
INDEX_WRITE_INFLIGHT_MAX_MIN_S = 60

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_WRITE_INFLIGHT_MAX_S",
        type=int,
        default=INDEX_WRITE_INFLIGHT_MAX_DEFAULT_S,
        description=(
            "Longest seconds the in-flight mark of one ChromaDB write is renewed. Past it the mark is left to "
            "lapse (with a warning naming the source, task and age) so a hung write cannot refuse the source for "
            "as long as its process lives. A write still running past this may land after a replacement run has "
            "claimed the source: the accepted residual, made visible by the warning (#22435). Minimum 60; the "
            "effective floor is never below AUTOBOT_CODEBASE_INDEX_WRITE_INFLIGHT_TTL_S (index_fence.py clamps it). "
            "Read by api/codebase_analytics/index_fence.py."
        ),
        component="analytics",
        range=(INDEX_WRITE_INFLIGHT_MAX_MIN_S, None),
    )
)

# Only serialises two workers enqueueing the same source at once; it never outlives that moment.
INDEX_ENQUEUE_MARK_TTL_DEFAULT_S = 10

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_ENQUEUE_MARK_TTL_S",
        type=int,
        default=INDEX_ENQUEUE_MARK_TTL_DEFAULT_S,
        description=(
            "Seconds the per-source admission mark of a codebase index job lives in Redis. Every admission "
            "(a start or an enqueue) takes it while it decides: follow the running job, report the queued "
            "entry, queue, or start. A request that finds it held is answered contended (retryable) and "
            "neither starts nor queues (#22435). Read by api/codebase_analytics/index_dedup.py (#23018)."
        ),
        component="analytics",
        range=(1, None),
    )
)

# A drain reserves a queued entry for this long before launching it; a reservation a dead worker left
# is re-queued once it has lapsed and no live run claim names its source. Above the claim TTL on purpose.
INDEX_RESERVATION_TTL_DEFAULT_S = 300

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_RESERVATION_TTL_S",
        type=int,
        default=INDEX_RESERVATION_TTL_DEFAULT_S,
        description=(
            "Seconds a queued codebase index entry stays reserved while a drain takes its run claim and "
            "launches it. A reservation left by a worker that died in between is re-queued once this has "
            "passed and no live run claim exists for its source; a source that runs is never launched twice "
            "(#23264). Minimum 1. Read by api/codebase_analytics/index_queue_reservation.py."
        ),
        component="analytics",
        range=(1, None),
    )
)

# One short re-read when two workers race for the same source and the winner has not written its claim yet.
INDEX_CONTENDED_RETRY_DEFAULT_S = 0.5

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S",
        type=float,
        default=INDEX_CONTENDED_RETRY_DEFAULT_S,
        description=(
            "Seconds POST /index waits before re-reading the holder of a source whose claim it lost "
            "to another worker that has not named its task yet. Effective range 0 to 5 seconds: "
            "index_dedup.py clamps a larger value to 5 and a negative one to 0, and a non-finite or "
            "malformed value falls back to the default. Read by "
            "api/codebase_analytics/endpoints/indexing.py (#23018)."
        ),
        component="analytics",
        range=(0.0, 5.0),
    )
)

# The last-owner mark must outlive any lapse window of a claim (a stalled worker can come back long after its
# claim expired and must still be told apart from a later run), so it is days, not the claim's minutes.
INDEX_LAST_OWNER_TTL_DEFAULT_S = 7 * 24 * 3600
INDEX_LAST_OWNER_TTL_MIN_S = 3600

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_INDEX_LAST_OWNER_TTL_S",
        type=int,
        default=INDEX_LAST_OWNER_TTL_DEFAULT_S,
        description=(
            "Seconds the per-source last-owner mark of a codebase index job lives in Redis. The mark names the "
            "task that claimed a source last, so a run whose claim lapsed with nobody taking it (it may renew) "
            "is told apart from one a later run claimed and finished with (it is superseded). It must outlive "
            "any lapse window of the claim, so it is far above AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S: minimum "
            "3600 and at least ten times the claim TTL (a smaller value is raised to that). Refreshed on every "
            "claim and every renewal. Read by api/codebase_analytics/index_dedup.py (#22435)."
        ),
        component="analytics",
        range=(INDEX_LAST_OWNER_TTL_MIN_S, None),
    )
)

# Redis's Lua refuses to unpack more than about 8000 values, and the guarded delete unpacks its keys.
CODEBASE_CACHE_DELETE_CHUNK_DEFAULT = 500
CODEBASE_CACHE_DELETE_CHUNK_MAX = 5000

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEBASE_CACHE_DELETE_CHUNK",
        type=int,
        default=CODEBASE_CACHE_DELETE_CHUNK_DEFAULT,
        description=(
            "How many codebase cache keys one guarded delete removes per script. Each chunk is atomic with the "
            "claim check; a source with more keys is cleared in several chunks, and a lost claim stops the "
            "remaining ones. Effective range 1 to 5000 (a value outside it is clamped): Redis's Lua cannot "
            "unpack about 8000 values, so a larger chunk would error. Read by "
            "api/codebase_analytics/index_fence.py (#22435)."
        ),
        component="analytics",
        range=(1, CODEBASE_CACHE_DELETE_CHUNK_MAX),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ANTI_PATTERN_CACHE_TTL",
        type=int,
        default=3600,
        description=(
            "Seconds the latest anti-pattern report stays cached; "
            "per-root reports use AUTOBOT_ANTI_PATTERN_ROOT_REPORT_TTL (#22359)."
        ),
        component="backend",
        range=(1, 604800),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ANTI_PATTERN_ROOT_REPORT_TTL",
        type=int,
        default=2592000,
        description="Seconds a per-root anti-pattern report is kept; matches the debt result lifetime (#22359).",
        component="backend",
        range=(1, 31104000),
    )
)

# --- cross-language analysis run (#22612) -------------------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CROSS_LANGUAGE_LEASE_SECONDS",
        type=int,
        default=120,
        description="Seconds a running cross-language analysis keeps its source after its last renewal.",
        component="analytics",
        range=(20, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CROSS_LANGUAGE_TIMEOUT_SECONDS",
        type=int,
        default=3600,
        description="Longest one cross-language analysis may run (scan and model calls) before it fails as timed out.",
        component="analytics",
        range=(60, 21600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CROSS_LANGUAGE_QUEUE_SECONDS",
        type=int,
        default=3600,
        description="Seconds a cross-language analysis may wait for a Celery worker before it counts as lost.",
        component="analytics",
        range=(60, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CROSS_LANGUAGE_SEMANTIC_SECONDS",
        type=int,
        default=1800,
        description="Longest the semantic comparison may take; default half the run limit, at most three quarters.",
        component="analytics",
        range=(10, 16200),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CROSS_LANGUAGE_RESULT_SECONDS",
        type=int,
        default=86400,
        description="Seconds a cross-language result and run outcome are kept; no longer than Celery keeps results.",
        component="analytics",
        range=(60, 2592000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_ANALYSIS_MAX_FILE_BYTES",
        type=int,
        default=1_000_000,
        description="A larger file is left out of code analyses and counted as left out (#24409).",
        component="analytics",
        range=(1_000, 100_000_000),
    )
)
