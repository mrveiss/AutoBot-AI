# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Company OS attachment storage and sweep env vars, moved from ``env_registry_llc`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES",
        type=int,
        default=200000,
        description=("Most files one orphan-attachment-file scan examines per sweep tick (#20160). Floored at 1."),
        range=(1, None),
        component="orchestrator",
    )
)

register_env_var(
    EnvVarSpec(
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

register_env_var(
    EnvVarSpec(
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
