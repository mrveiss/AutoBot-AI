# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Backend-services AUTOBOT_* environment variable registrations.

New sibling module (#15710), following the pattern ``env_registry_slm.py``'s
docstring records: ``env_registry.py`` is closed to new entries -- it sits at
its grandfathered file-size ceiling (#14236) with no slack, so a variable
that needs registering goes in its own per-component module instead of
raising that ceiling. ``env_registry_agent_runtime.py`` holds the sibling
population sized in the same sweep for the agent-loop/orchestration side;
this one holds the rest -- chat, sessions, workspaces, memory, notifications,
auth, tooling, and knowledge indexing. #15151 later added three ``network``
vars found the same way, from a different reader shape (see below).

Same #15710 provenance as ``env_registry_agent_runtime``, which states it:
read through a bare ``os.environ.get`` cast the registry checker could not
see, converted to ``env_utils`` and registered here.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared.env_registry import EnvVarSpec, register_env_var
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DESKTOP_CONTROL_LOCK_TTL_SECONDS",
        type=int,
        default=120,
        description=(
            "Idle-TTL for a desktop-control lock: if not refreshed within "
            "this window, it auto-expires and control returns to the agent. "
            "Raising it tolerates a longer human takeover before "
            "auto-release; lowering it returns control to the agent sooner "
            "after the human goes idle (api/desktop_control_lock.py)."
        ),
        component="desktop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SESSION_ROLE_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "TTL, in seconds, for a chat session's role binding in Redis. "
            "Raising it keeps a session's assigned role valid longer between "
            "activity; lowering it expires it sooner, requiring the role to "
            "be re-resolved (chat_workflow/session_role.py)."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SESSION_WORK_ITEM_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "TTL, in seconds, for a chat session's work-item binding in "
            "Redis. Raising it keeps the session-to-work-item link valid "
            "longer between activity; lowering it expires it sooner "
            "(chat_workflow/session_work_item.py)."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SHARED_LINK_DEFAULT_TTL",
        type=int,
        default=0,
        description=(
            "Default TTL, in seconds, applied to a newly created chat shared "
            "link when the caller does not specify one (0 means the link "
            "never expires unless a TTL is explicitly requested). Raising it "
            "shortens how long a share defaults to being valid before "
            "expiring (api/chat_shared_links.py)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SHARED_LINK_ACCESS_RPM",
        type=int,
        default=10,
        description=(
            "Per-client-IP requests-per-minute ceiling on the unauthenticated "
            "shared-link /access endpoint (GH#9127). Raising it tolerates a "
            "faster burst of password attempts before rate-limiting; "
            "lowering it rate-limits sooner (api/chat_shared_links.py)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SHARED_LINK_ACCESS_RPH",
        type=int,
        default=100,
        description=(
            "Per-client-IP requests-per-hour ceiling on the unauthenticated "
            "shared-link /access endpoint (GH#9127). Raising it tolerates "
            "more password attempts per hour before rate-limiting; lowering "
            "it hardens against brute force sooner, at the risk of blocking "
            "a legitimate slow guesser (api/chat_shared_links.py)."
        ),
        component="chat",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_INDEX_GIT_TIMEOUT_SECONDS",
        type=int,
        default=10,
        description=(
            "Ceiling on each read-only git call the code indexer's "
            "provenance lookups make. Raising it tolerates a slower git "
            "history walk on a large repo; lowering it fails a stalled git "
            "call faster, at the risk of a false timeout on a legitimately "
            "slow repo (services/knowledge/code_indexer.py)."
        ),
        component="knowledge",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_COGNIFIER_BATCH_MAX_TOKENS_PER_CHUNK",
        type=int,
        default=1024,
        description=(
            "Per-chunk token budget used to scale max_tokens with the number "
            "of chunks packed into one batched cognifier extraction call "
            "(#11012). Raising it reduces truncation risk for large chunks; "
            "lowering it caps per-chunk cost, at the risk of truncating "
            "longer chunks (knowledge/pipeline/cognifiers/llm_utils.py)."
        ),
        component="knowledge",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_COGNIFIER_BATCH_MAX_TOKENS_CAP",
        type=int,
        default=8192,
        description=(
            "Absolute ceiling on the max_tokens sent for a batched cognifier "
            "extraction call, regardless of batch size (#11012). Raising it "
            "allows a larger batched response before truncation; lowering it "
            "protects against an oversized request to the LLM provider "
            "(knowledge/pipeline/cognifiers/llm_utils.py)."
        ),
        component="knowledge",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VERBATIM_RECENCY_WEIGHT",
        type=float,
        default=0.2,
        description=(
            "Weight blending recency decay into verbatim recall's similarity "
            "ranking (GH#11163); 0.0 disables the blend (pure semantic "
            "order). Raising it favors recent turns more over "
            "equally-similar older ones; lowering it toward 0 reverts closer "
            "to pure semantic ranking (memory/verbatim_store.py)."
        ),
        component="memory",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VERBATIM_RECENCY_HALFLIFE_SECONDS",
        type=float,
        default=7 * 24 * 3600,
        description=(
            "Half-life, in seconds, of the exponential recency decay applied "
            "when re-ranking verbatim recall results (GH#11163). Raising it "
            "makes recency matter over a longer window (older turns stay "
            "competitive longer); lowering it decays older turns faster, "
            "favoring very recent ones more strongly (memory/verbatim_store.py)."
        ),
        component="memory",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_MAX_COUNT",
        type=int,
        default=20,
        description=(
            "Maximum number of concurrent task workspace containers allowed "
            "(GH#10544). Raising it allows more concurrent workspaces at the "
            "cost of more host resource usage; lowering it caps concurrent "
            "workspace count more tightly (services/docker_task_workspace.py)."
        ),
        component="workspace",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_DISK_MB",
        type=int,
        default=2048,
        description=(
            "Disk quota, in MB, applied to a task workspace's storage_opt "
            "size where the storage driver honours it (GH#10544, GH#11694). "
            "Raising it allows a workspace to use more disk; lowering it "
            "caps it more tightly (services/docker_task_workspace.py)."
        ),
        component="workspace",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_IDLE_SECONDS",
        type=int,
        default=4 * 3600,
        description=(
            "Idle-expiry window, in seconds, after which an unused task "
            "workspace container is torn down (GH#10544). Raising it keeps "
            "an idle workspace around longer for reuse; lowering it "
            "reclaims idle workspace resources sooner "
            "(services/docker_task_workspace.py)."
        ),
        component="workspace",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_CPU_QUOTA",
        type=int,
        default=100000,
        description=(
            "CPU quota (Docker cpu-quota microseconds per 100ms period) "
            "applied to a task workspace container (GH#10544). Raising it "
            "allows a workspace container more CPU time per period; "
            "lowering it throttles it more tightly "
            "(services/docker_task_workspace.py)."
        ),
        component="workspace",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKSPACE_PIDS_LIMIT",
        type=int,
        default=512,
        description=(
            "PID-count limit (Linux pids cgroup) applied to a task workspace "
            "container, capping process count so a fork-bomb inside it "
            "cannot exhaust host PIDs (GH#11059). Raising it allows more "
            "processes inside a workspace; lowering it hardens against a "
            "fork-bomb more tightly, at the risk of limiting legitimate "
            "parallelism (services/docker_task_workspace.py)."
        ),
        component="workspace",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PUSH_NOTIFICATION_TTL",
        type=int,
        default=86400,
        description=(
            "TTL, in seconds, applied to a web-push notification payload "
            "(#6743). Raising it lets a push provider retry delivery over a "
            "longer window; lowering it drops a stale, undelivered "
            "notification sooner (services/push_notification_service.py)."
        ),
        component="notifications",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RUN_JWT_DENYLIST_TIMEOUT_S",
        type=float,
        default=2.0,
        description=(
            "Redis lookup budget, in seconds, for the run-JWT denylist check "
            "on the auth path (#12751). Raising it tolerates a slower Redis "
            "before treating it as unavailable (fail-closed); lowering it "
            "falls over to fail-closed sooner on a slow Redis "
            "(services/run_jwt.py)."
        ),
        component="auth",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_UNMATCHED_OUTPUT_CHARS",
        type=int,
        default=20000,
        description=(
            "Cap on unmatched tool-output characters retained before the "
            "filter truncates. Raising it keeps more raw output for "
            "unmatched patterns; lowering it truncates sooner, reducing "
            "memory/storage per tool call (services/tool_output_filter.py)."
        ),
        component="tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEE_RETENTION_HOURS",
        type=int,
        default=168,
        description=(
            "Hours an oversized tool-output tee file is kept on disk before "
            "being pruned (#14142). Raising it keeps oversized captured "
            "output available longer for later inspection; lowering it "
            "prunes it sooner, saving disk (services/tool_output_filter.py)."
        ),
        component="tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PAPERCLIP_COMMENT_DEDUP_TTL",
        type=int,
        default=3600,
        description=(
            "TTL, in seconds, for the idempotency key that deduplicates a "
            "Paperclip issue comment. Raising it widens the window in which "
            "a retried comment is treated as a duplicate; lowering it "
            "narrows that window, risking a duplicate comment on a slow "
            "retry (autobot_shared/paperclip_client.py)."
        ),
        component="paperclip",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PASSWORD_CHANGE_SESSION_MAX_ATTEMPTS",
        type=int,
        default=5,
        description=(
            "Password-change attempts allowed per CLIENT on the session auth surface before a 429 "
            "(autobot-backend/api/auth.py). Deliberately looser than the targeted limiter below: this "
            "one keys on the caller's client id and guards a self-service form, where a legitimate "
            "user mistyping their current password is the common case (#15757)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PASSWORD_CHANGE_SESSION_WINDOW_SECONDS",
        type=int,
        default=300,
        description=("Sliding window for AUTOBOT_PASSWORD_CHANGE_SESSION_MAX_ATTEMPTS, in seconds (#15757)."),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PASSWORD_CHANGE_TARGETED_MAX_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Password-change attempts allowed per TARGET USER, and per calling actor when the actor "
            "differs from the target, on the user-management surface "
            "(autobot-backend/user_management/middleware/rate_limit.py). Stricter than the session "
            "limiter because this path includes admin reset of another user's password, where "
            "repeated attempts against one victim -- or one caller walking many target ids -- is the "
            "threat rather than a typo (#15743, #15757)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PASSWORD_CHANGE_TARGETED_WINDOW_SECONDS",
        type=int,
        default=1800,
        description=(
            "Sliding window for AUTOBOT_PASSWORD_CHANGE_TARGETED_MAX_ATTEMPTS, in seconds. Six times "
            "the session window: a slower, stricter limit for the higher-value surface (#15757)."
        ),
        component="backend",
    )
)

# #15151: read via autobot_shared.ssot_config's pydantic Field(alias=...), not
# os.environ.get/env_utils, so check_env_var_registry.py never saw these three
# either -- the same visibility gap #15710 (the module docstring above) closed
# for a different reader shape. docs/guides/CONFIGURATION_GUIDE.md had
# documented three wrong/dead names for these (AUTOBOT_PLAYWRIGHT_HOST,
# AUTOBOT_PLAYWRIGHT_API_PORT, AUTOBOT_PLAYWRIGHT_VNC_PORT); the guide is
# fixed in the same change that adds this registration.
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_SERVICE_HOST",
        type=str,
        default="127.0.0.1",
        description="Hostname or IP of the Playwright/browser automation service (services/playwright_service.py).",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_SERVICE_PORT",
        type=int,
        default=9001,
        description="Port of the Playwright/browser automation service. 9001, not 3000 -- that's Grafana's (#4052).",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PORT",
        type=int,
        default=6080,
        description="Port of the VNC web interface (novnc), used by the desktop-control/VNC proxy surface.",
        component="network",
    )
)

# Registered here, not beside AUTOBOT_REDIS_PASSWORD in env_registry.py: that
# module is closed to new entries at its file-size ceiling (see the docstring).
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_USERNAME",
        type=str,
        default=None,
        description=(
            "Redis ACL username, sent with the password as AUTH user password "
            "(omit to keep the password-only AUTH, #16626)."
        ),
        component="redis",
    )
)


register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODE_SOURCE_ALLOWED_ROOTS",
        type=str,
        default=FLEET_INSTALL_ROOT,
        description=(
            "Comma-separated roots a code-source repo_path may live under (#17300). The value "
            "arrives from a POST body and used to reach Path(...).is_dir()/.iterdir() unconfined, "
            "so any authenticated user could probe for arbitrary paths on the host -- these routes "
            "are gated by get_current_user, not by an admin role. The default is the default "
            "repo_path, so an ordinary deployment needs no change; a checkout elsewhere is added "
            "here rather than the code permitting everything by omission."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ORPHAN_GRACE_HOURS",
        type=int,
        default=24,
        description=(
            "An orphan-storage detector (#17038/#17039) excludes anything younger than this many hours, "
            "so a clone or file still being written is never offered for cleanup. Clamped to at least 1 -- "
            "0 would offer data mid-write. Raising it widens the safety window before a genuine orphan is "
            "even listed; lowering it surfaces one sooner (services/orphan_storage.py)."
        ),
        component="storage",
        range=(1, 720),
    )
)


# #17651: the call-graph endpoint AST-parses every `.py` file under the scan
# root on every cache miss (6,293 in this repo) and was unbounded by #13468's
# decision. Registered HERE rather than in `env_registry.py` for the reason this
# module's own docstring gives -- that file sits at its grandfathered ceiling
# with no slack, and `env_registry_backend.py` is five lines from MAX_LINES.
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CALL_GRAPH_SCAN_BUDGET_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Seconds the call-graph AST scan may run before it stops and reports the scope it "
            "covered. Default 30 -- half the tightest /api/ proxy_read_timeout the repo ships "
            "(60s in the container config and user template; 300s from the bare-metal "
            "installer), because a scan that "
            "outlives the gateway returns 504 to the browser while the backend keeps working, "
            "so the route's own files_scanned/files_total/truncated reporting never reaches the "
            "client. Non-positive means unbounded, which is the pre-#17651 behaviour."
        ),
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_VECTORIZE_CHECK_INTERVAL_SECONDS",
        type=int,
        default=300,
        description=(
            "Seconds between vector-reconciler wakes (#17548). The reconciler finds knowledge "
            "facts that were stored but never vectorised -- the declared half of the projection "
            "contract that previously never ran. Env-backed rather than a literal because the "
            "cadence suiting a KB with a handful of facts is not the one suiting a large one, and "
            "floored at 30s so a misconfiguration cannot turn it into a busy loop against Redis. "
            "Prefixed AUTOBOT_ deliberately: the registry's sweep is keyed on that prefix, so an "
            "unprefixed name is not reported as unregistered, it is invisible (#17751)."
        ),
        component="knowledge",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TURN_TIMEOUT_SECONDS",
        type=float,
        default=1800.0,
        description=(
            "Total wall-clock budget for one LangGraph chat turn, across every LLM call and tool "
            "step in it (chat_workflow/turn_control.py, #17273). A turn that exceeds it is "
            "cancelled, its checkpoint dropped, and the client told the model took too long. A "
            "turn parked on a command-approval interrupt has returned, so the wait for a human "
            "is not counted against it."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS",
        type=float,
        default=600.0,
        description=(
            "Total timeout for a single streaming chat LLM request, connect included "
            "(chat_workflow/turn_control.py, #17273). The request previously set a connect "
            "timeout only, so a model that accepted the connection and then stalled held the "
            "turn forever."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS",
        type=float,
        default=5.0,
        description=(
            "How long a chat turn-cancel request waits for the other backend workers that were "
            "listening to confirm they stopped their turn (chat_workflow/turn_cancel_bus.py, "
            "#18448). A worker that does not answer in time makes the response report "
            "'unconfirmed' rather than a false 'no_active_turn'. Must be positive and finite."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UPLOAD_DIR",
        type=str,
        default="",
        description="Transcriber uploads, the only base the path guard allows; empty: <TRANSCRIBER_DATA_DIR>/uploads.",
        component="backend",
    )
)

from autobot_shared import env_registry_chat_attachments  # noqa: E402,F401 -- registers #20195 vars; see its docstring
from autobot_shared import env_registry_rate_limit  # noqa: E402,F401 -- registers #18087 vars; see its docstring
from autobot_shared import env_registry_vnc  # noqa: E402,F401 -- registers #22144 VNC vars; see its docstring
from autobot_shared import env_registry_restart  # noqa: E402,F401 -- registers #22946 restart vars; see its docstring
