# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared-link and password-change limits, moved from ``env_registry_backend_services`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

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
