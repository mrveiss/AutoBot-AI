# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Rolling chat-history summary (#20852) and chat-model GPU-layer (#22257) AUTOBOT_* registrations.

A sibling of ``env_registry_chat_attachments`` (which imports this module, because
``env_registry.py`` is closed to new entries); the contract is ``env_registry``'s.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_RECENT_TURNS",
        type=int,
        default=2,
        description="Chat turns kept verbatim in the prompt; older turns are folded into a rolling summary.",
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "Redis lifetime of a session's rolling chat summary. Kept longer than the rebuild age (raised to twice "
            "AUTOBOT_ROLLING_SUMMARY_REBUILD_AGE_SECONDS if set lower), so a stale summary still serves the prompt "
            "while the background rebuild runs. Only a session with no key (a brand-new worker or a session "
            "idle past this) gets no summary on its first turn."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_REBUILD_AGE_SECONDS",
        type=int,
        default=3600,
        description=(
            "Age of a rolling chat summary since its last rebuild from the durable chat history, past which the next "
            "refresh rebuilds it instead of extending it (bounds drift from folding a summary into a summary)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_FAILURE_BACKOFF_SECONDS",
        type=int,
        default=300,
        description=("Quiet period after a failed rolling-summary attempt before another is made."),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_LOCK_MARGIN_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds added to one summariser call's timeout to make the per-session refresh lock lifetime. The lock is "
            "renewed before EACH summariser gateway call, and the summary write is refused if the lock was lost, so a "
            "crashed refresh blocks the next one for at most this long plus one summariser timeout."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_CHUNK_TURNS",
        type=int,
        default=10,
        description=(
            "Chat turns folded into the rolling summary per summariser call group; a rebuild folds from the OLDEST "
            "turn in chunks of this size, storing the progress after each chunk, so none is dropped."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROLLING_SUMMARY_MAX_CHUNKS",
        type=int,
        default=20,
        description=(
            "Cost ceiling: most chunks one rolling-summary refresh folds. When a rebuild needs more, a warning is "
            "logged and the remaining (newest) turns are folded by the following refreshes; no turn is dropped."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_KNOWLEDGE_MAX_CHUNKS",
        type=int,
        default=4,
        description=(
            "Most summariser calls (each of at most AUTOBOT_SUMMARIZER_INPUT_MAX_CHARS characters) a chat-to-knowledge "
            "transcript may need, counted exactly by the summariser before the first call; a longer chat is refused "
            "with an error instead of costing unbounded LLM calls."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SUMMARIZER_DEFAULT_MAX_TOKENS",
        type=int,
        default=500,
        description=(
            "Output token cap, and the length the prompt asks for, for every conversation summary that "
            "names no other (rolling summary, compact hook, overflow protection, /chat/summarize)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SUMMARIZER_INPUT_MAX_CHARS",
        type=int,
        default=24000,
        description=(
            "Conversation characters sent to the summariser in one call; longer input is summarised in chunks. A "
            "single message longer than this is split across calls, never cut: every character is summarised."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SUMMARIZER_TIMEOUT_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Seconds one summariser LLM call a request waits on may take before it is abandoned. The background "
            "rolling refresh adds its output cap divided by AUTOBOT_SUMMARIZER_MIN_TOKENS_PER_SECOND to it."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SUMMARIZER_MIN_TOKENS_PER_SECOND",
        type=float,
        default=1.0,
        description=(
            "Slowest generation rate, in tokens per second, the background rolling refresh still waits for: its "
            "deadline is AUTOBOT_SUMMARIZER_TIMEOUT_SECONDS plus max_tokens / this, and the rolling-summary lock "
            "is sized from it."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_OWNER_INDEX_COMPLETE_TTL",
        type=int,
        default=86400,
        range=(1, 2591999),
        description=(
            "Seconds the per-user marker that says the chat owner index is complete lives; without it the "
            "index is rebuilt from the session files (security/session_owner_index.py, #21664). Kept below "
            "the 30-day index TTL so the marker never outlives the index."
        ),
        component="chat",
    )
)

# --- chat share adoption (#18890) ---

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SESSION_SHARE_ADOPT_LOCK_TTL_MS",
        type=int,
        default=60000,
        description=(
            "How long one worker may hold the lock while it copies pre-table Redis chat shares into the "
            "durable table (#18890). A crashed holder frees it after this long."
        ),
        component="security",
        range=(1000, 600000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SESSION_SHARE_ADOPT_WAIT_SECONDS",
        type=int,
        default=30,
        description=(
            "How long a worker that lost the adoption lock waits for the other to finish before an unshare "
            "fails closed (#18890)."
        ),
        component="security",
        range=(0, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_INTERPRETATION_TIMEOUT_SECONDS",
        type=float,
        default=60.0,
        description=(
            "Own time budget of one post-command LLM interpretation (chat_workflow/interpretation_guard.py, "
            "#21938), so an auxiliary call cannot use up the chat turn's budget. On expiry the interpretation is "
            "dropped and the command's result stands."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TOPIC_GUIDANCE",
        type=bool,
        default=False,
        description=(
            "Append topic guidance (installation, architecture, troubleshooting, API) to the chat system prompt when "
            "the message matches a topic keyword (intent_classifier.apply_topic_guidance, called from "
            "chat_workflow/llm_handler.py, #21678). Off by default: it changes the prompt of every matching turn."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_NUM_GPU",
        type=str,
        default=None,
        description=(
            "Ollama num_gpu (layers on the GPU) sent with every chat-model request. Unset: all layers when "
            "this host has an NVIDIA GPU (nvidia-smi answers), else the option is left out. An integer >= 0 "
            "is sent as is; 'off' or a negative number leaves the option out. Set it when Ollama runs on "
            "another host than the backend (#22257)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_MAX_PER_PAGE",
        type=int,
        default=100,
        range=(1, None),
        description=(
            "Largest per_page a client may request on any chat session route "
            "(api/chat_sessions_pagination.py, #22100). "
            "A request past it, or with page below 1, is refused with 400 on every such route. Minimum 1. "
            "The default page size is min(50, this bound)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_KEEP_ALIVE",
        type=str,
        default=None,
        description=(
            "Ollama keep_alive (idle time before the model unloads, e.g. '10m') sent as a top-level field with "
            "every chat-model request. Unset: the Ollama server's own default applies and the field is left out "
            "(#22809)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_TEMPERATURE",
        type=float,
        default=0.7,
        description=(
            "Chat sampling temperature, the one value both chat paths send: the GUI chat request options and the "
            "LLMService CHAT task default (#23428). A value that is not a finite number is logged and ignored. "
            "The legacy name `LLM_TEMPERATURE` is a deprecated alias; when both are set this one wins."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_TOP_P",
        type=float,
        default=0.9,
        description=(
            "Chat nucleus-sampling top_p, the one value both chat paths send (#23428). A value that is not a "
            "finite number is logged and ignored. The legacy name `LLM_TOP_P` is a deprecated alias; when both "
            "are set this one wins."
        ),
        component="chat",
    )
)

# --- config registry Redis tier (#22450) ---
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CONFIG_REGISTRY_REDIS_ACQUIRE_TIMEOUT_SECONDS",
        type=float,
        default=2.0,
        description=(
            "Deadline in seconds for the config registry to acquire its async Redis client. On timeout "
            "it falls back to env/registry defaults instead of waiting out connection-pool retry delays."
        ),
        component="redis",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_DELTA_HOLD_MAX_CHARS",
        type=int,
        default=4096,
        description=(
            "Delta reply stream (#23257): the longest tail held back for one open construct (an unpaired tag opener "
            "or an unclosed code span) before it is released as literal text so deltas keep flowing. Past it the "
            "final frame, not the concatenated deltas, is authoritative."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_DELETE_TOMBSTONE_TTL",
        type=int,
        default=3600,
        description=(
            "Seconds the delete tombstone (#23333) keeps the Redis conversation cache from being republished for a "
            "deleted chat. Must exceed any in-flight cache refill. Clamped to 60-604800."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_CACHE_DROP_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Tries made to clear a deleted chat's Redis cache keys before the delete is logged as unclean (#23333). "
            "Clamped to 1-10."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_REDIS_REACQUIRE_INTERVAL_S",
        type=int,
        default=30,
        description=(
            "Seconds a chat handler that found no Redis client (disabled, or down) waits before asking for one "
            "again, so the conversation cache comes back without a connect attempt on every request (#23287). "
            "Clamped to 1-3600."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TIMEOUT",
        type=int,
        default=120,
        description=(
            "Seconds POST /api/chat waits for one whole turn (api/chat.py, #1907). Unset, it "
            "follows AUTOBOT_TIMEOUT_LLM_LONG (#23503): the old fixed 30 s cut a local-model turn."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_KEPT_FACTS_TTL",
        type=int,
        default=86400,
        description=(
            "Seconds the memory graph remembers which entries a deleted chat gave up and that stay (#23904), so a "
            "repeated delete still counts them. Removed earlier once the delete is answered. Clamped to 60-604800."
        ),
        component="chat",
    )
)
