# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AI/LLM AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` to keep that file under its grandfathered
file-size ceiling (#14236) — the module was already at its ceiling, and this
is the "ai" component's registrations: provider back-off and degradation,
delegation, plan generation, and trajectory capture/retrieval/pruning. All
genuinely one cohesive area (LLM-facing behaviour), so it moves as a unit
rather than being split arbitrarily (#14856).

Three "ai" vars — ``AUTOBOT_CLASSIFICATION_MODEL``, ``AUTOBOT_OLLAMA_BASE_URL``,
``AUTOBOT_ORCHESTRATOR_MODEL`` — stay behind in ``env_registry.py`` rather than
moving here, deliberately: each carries a hardcoded default or description
value already recorded in ``pipeline-scripts/hardcoded_values_baseline.txt``
keyed to ``autobot_shared/env_registry.py``, and ``check_baseline_no_growth.sh``
has no route to repoint a baseline entry onto a file that did not exist at the
PR's base ref — by its own documented design, a moved file's new path is
always "this change created it, so the value in it is new, not pre-existing"
(#14856). Moving those three would either strand the old baseline entries
(failing ``--audit-baseline``) or add new ones the growth guard refuses
outright. Leaving them in place sidesteps a real gap in that guard rather than
working around it. See #13131 for the same shape in a different tool
(Semgrep).

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var
from autobot_shared.llm_provider_order import DEFAULT_ORDER

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_SWITCH_TIMEOUT_SECONDS",
        type=float,
        default=5.0,
        description=(
            "How long a default LLM request waits for the shared provider switch before it counts as "
            "unreadable and the request fails (services/llm_provider_switch.py)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_MAX_RETRY_AFTER_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Cap applied to a provider's `Retry-After`. Without it a provider "
            "advertising a long back-off would stall a request for that whole "
            "period (services/llm_service.py)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OPENVINO_CACHE_DIR",
        type=str,
        default=None,
        description=(
            "Directory for compiled OpenVINO model artefacts. Unset: "
            "shared_cache_path('openvino') in the user cache, never the repo (#19553)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRAJECTORY_CAPTURE_CONCURRENCY",
        type=int,
        default=2,
        description=("Concurrent trajectory judge calls. Bounded so a burst of turns cannot stampede " "the LLM."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRAJECTORY_CONTEXT",
        type=bool,
        default=True,
        description=(
            "Search past trajectories before answering. Defaults on because the search is "
            "one vector query; capture is gated separately since it spends a judge call."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRAJECTORY_TIMEOUT_S",
        type=float,
        default=0.15,
        description=(
            "Seconds the pre-answer trajectory search may take. It rides the response hot "
            "path, so a cold or slow collection must never delay first token."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRAJECTORY_TASK_CHARS",
        type=int,
        default=1000,
        description=(
            "Characters of each past task kept in the pre-answer trajectory block, clamped to 100-4000. "
            "It bounds the content firewall's scan, which the search timeout cannot interrupt (#23812)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TRAJECTORY_TOP_K",
        type=int,
        default=3,
        description=("How many past trajectories the pre-answer search retrieves, clamped to 1-10."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DELEGATION_ENABLED",
        type=bool,
        default=False,
        description=(
            "Master switch for the delegate tool. Off, it records the delegation request " "and does not dispatch it."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FACT_FORCING",
        type=bool,
        default=False,
        description=("Enable the fact-forcing gate, which requires an answer to cite retrieved " "facts."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_TOKEN_BUDGET_PER_RUN",
        type=int,
        default=0,
        description=(
            "Cumulative token ceiling (input plus output) for one run. Zero disables the "
            "gate, which is the shipped default (#11541)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_TOKEN_BUDGET_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "Seconds a run's cumulative token counter survives in Redis, bounding memory "
            "for abandoned sessions. Refreshed on every increment."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEV_LOOP_TOKEN_BUDGET",
        type=int,
        default=0,
        description=(
            "Cumulative token ceiling for AutoBot's own dev-loop participation (#17091). "
            "Zero disables the spend gate, which is the shipped default; the rate ceiling "
            "below is independent of it."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEV_LOOP_BUDGET_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "Seconds the dev loop's cumulative token counter survives in Redis. Refreshed "
            "on every recorded action, so it is a floor on how long spend is remembered."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEV_LOOP_RATE_PER_HOUR",
        type=int,
        default=0,
        description=(
            "Dev-loop actions allowed per fixed UTC hour window (#17091). Zero disables the "
            "rate gate. Checked before every action, never after."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_DELEGATIONS_PER_TURN",
        type=int,
        default=5,
        description=("Delegate calls allowed in a single LLM turn — a fan-out bound, not a quality " "setting."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_DELEGATION_DEPTH",
        type=int,
        default=2,
        description=("How deep delegation may nest before it is refused, bounding runaway recursive " "delegation."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLAN_BEST_OF_N_COUNT",
        type=int,
        default=3,
        description=(
            "How many candidate plans best-of-N generates before selection. Clamped to a "
            "minimum of 2, since best-of-1 is not a selection."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROVIDER_DEGRADATION_TTL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds a provider stays marked degraded after a failure before traffic is " "offered to it again."
        ),
        component="ai",
    )
)

# Observed-headroom routing (#15028): the routing floor and the age past which a reading is ignored.
for _name, _default, _description in (
    (
        "AUTOBOT_LLM_HEADROOM_FLOOR",
        0.05,
        "Remaining fraction of a rate-limit window at or below which routing moves on.",
    ),
    (
        "AUTOBOT_LLM_HEADROOM_MAX_AGE_SECONDS",
        120.0,
        "Age in seconds beyond which an observed rate-limit reading is ignored.",
    ),
):
    register_env_var(EnvVarSpec(name=_name, type=float, default=_default, description=_description, component="ai"))

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_QUOTA_HEADROOM_TTL_SECONDS",
        type=int,
        default=3600,
        description=("Seconds a recorded provider rate-limit headroom reading stays valid before " "it expires."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_CONSOLIDATE_SCAN_LIMIT",
        type=int,
        default=50000,
        description=("Rows a consolidation pass may scan, keeping the pass bounded on a large " "trajectory store."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_OUTCOME_PARTIAL_MIN",
        type=float,
        default=0.4,
        description=(
            "Reward at or above which a trajectory outcome is 'partial'. Below it the " "outcome is a failure (#11280)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_OUTCOME_SUCCESS_MIN",
        type=float,
        default=0.7,
        description=(
            "Reward at or above which a trajectory outcome is 'success'. The canonical "
            "threshold, so callers stop re-deriving it inline (#11280)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_PRUNE_MAX_AGE_DAYS",
        type=int,
        default=30,
        description=("Age in days beyond which a low-reward trajectory is eligible for pruning " "(#11263)."),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_PRUNE_REWARD_FLOOR",
        type=float,
        default=0.4,
        description=(
            "Reward below which an aged trajectory is pruned. Stale low-reward failures are "
            "noise that costs retrieval precision (#11263)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TRAJECTORY_USER_SCOPED",
        type=bool,
        default=True,
        description=(
            "Scope trajectory retrieval by user as well as tenant. tenant_id alone is "
            "insufficient in single-company deployments where org_id is empty or identical "
            "for everyone (#11089). On, a search needs a user id. Off (shared organisation "
            "learning), it needs a tenant id instead and returns nothing without one (#23812)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_PROVIDER_ORDER",
        type=str,
        default=DEFAULT_ORDER,
        description=(
            "Comma-separated provider preference order for the registry's fallback chain, in which "
            "`*` means 'then every other registered provider, in registration order' (#15500). Before "
            "this existed the order was statement order in _populate_default_providers, so Ollama was "
            "always primary and an operator's paid provider was reached only once Ollama failed. A list "
            "without `*` is exhaustive: unnamed providers stay registered and reachable by explicit "
            "request but are absent from the fallback chain, which is how a provider is held out of the "
            "generation path rather than merely demoted. The default reproduces the previous order. "
            "Parsed by autobot_shared/llm_provider_order.py, which owns the default this entry shows."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GENERATION_REQUEST_TIMEOUT_S",
        type=float,
        default=300.0,
        description=(
            "Seconds a synchronous image/video generation call may run, applied as both the total and "
            "the read timeout. The pooled HTTP client's default (30s total, 10s read) is too short for a "
            "provider that holds the connection silent while it renders; 300s matches the pre-pooling "
            "behaviour (autobot_shared/generation_http_timeouts.py, #12979)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GENERATION_POLL_TIMEOUT_S",
        type=float,
        default=30.0,
        description=(
            "Seconds a generation status poll or enqueue-only submit may take, as both total and read "
            "timeout. Lowering it fails a wedged poll sooner (autobot_shared/generation_http_timeouts.py, "
            "#12979)."
        ),
        component="ai",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GENERATION_CONNECT_TIMEOUT_S",
        type=float,
        default=10.0,
        description=(
            "Seconds to establish the connection for an image/video generation call; the pooled default "
            "is 5s (autobot_shared/generation_http_timeouts.py, #12979)."
        ),
        component="ai",
    )
)

# --- speech egress and audio decode bounds (#17778) --------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIO_UPLOAD_MAX_BYTES",
        type=int,
        default=52428800,
        description=(
            "Largest audio upload, in bytes, the multimodal audio routes accept before any decode or "
            "ffmpeg work; larger bodies get HTTP 413 (media/audio/upload_limits.py, #17778)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AUDIO_DECODE_MAX_SECONDS",
        type=float,
        default=600.0,
        description=(
            "Longest audio, in seconds, taken whole into memory. It refuses nothing: a longer recording stays on "
            "disk and is transcribed piece by piece, without a voice command or an audio embedding, and an audio "
            "upload longer than this is handed to the transcriber's background run, answered with 202 "
            "(media/audio/decode.py, chunked_transcription.py, #23731)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MEDIA_DISK_RESERVE_BYTES",
        type=int,
        default=1073741824,
        description=(
            "Disk space, in bytes, media downloads and decoding keep free. Work stops with a clear message before "
            "the reserve would be used up (media/audio/disk_reserve.py, #23731)."
        ),
        component="voice",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MEDIA_DOWNLOAD_STALL_SECONDS",
        type=float,
        default=120.0,
        description=(
            "Longest a media download by URL may go without receiving anything before it is stopped. There is no "
            "limit on its total time (knowledge/connectors/audio_connector.py, #23731)."
        ),
        component="voice",
        range=(0.1, 86400.0),
    )
)

# --- voice notes on messaging channels (#23107) ------------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_VOICE_NOTE_MAX_SECONDS",
        type=float,
        default=600.0,
        description=(
            "Longest voice note, in seconds, from a messaging channel that is transcribed; a longer one is answered "
            "with a notice. AUTOBOT_AUDIO_UPLOAD_MAX_BYTES limits its size (services/channel_voice_note.py, #23107)."
        ),
        component="voice",
        range=(1.0, 1800.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX",
        type=int,
        default=4,
        description=(
            "Most voice notes downloaded and transcribed at once, and most messages answered behind their webhook "
            "request at once; past it a note waits its turn and a request waits (services/channel_voice_note.py, "
            "channel_turn_order.py, #23107)."
        ),
        component="voice",
        range=(1, 64),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHANNEL_MEDIA_MAX_BYTES",
        type=int,
        default=104857600,
        description=(
            "Largest WhatsApp image, video or document that is downloaded; a larger one reaches the agent as a "
            "placeholder without its size. Voice notes use AUTOBOT_AUDIO_UPLOAD_MAX_BYTES (api/whatsapp.py, #23107)."
        ),
        component="voice",
        range=(1, None),
    )
)
