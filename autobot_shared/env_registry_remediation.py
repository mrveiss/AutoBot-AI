# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Service remediation, restart and code-update playbook env vars, moved from ``env_registry_backend`` (#17920)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REMEDIATION_HEARTBEAT_WAIT_S",
        type=int,
        default=90,
        description=(
            "Seconds to wait for a heartbeat after the reconciler restarts a node's agent "
            "before recording the remediation as failed. Remediation exists to restore the "
            "heartbeat, so the heartbeat is what success means — the restart exiting 0 only "
            "says the command ran (services/reconciler.py, #14344)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REMEDIATION_HEARTBEAT_POLL_S",
        type=int,
        default=5,
        description=(
            "How often to re-read the node row while waiting for a post-restart heartbeat "
            "(services/reconciler.py, #14344)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REMEDIATION_PASS_BUDGET_S",
        type=int,
        default=120,
        description=(
            "Seconds after which one reconciler pass starts no further node restarts; the same "
            "budget applies on its own to failed services. The rest wait for the next pass, longest "
            "waiting first. Each of the two can hold up the health, rollback and role checks for this "
            "long plus one restart, whatever the number of failed nodes or services "
            "(services/remediation_pass.py, #14383)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NODE_PING_CONCURRENCY",
        type=int,
        default=20,
        description=(
            "How many nodes with a missing heartbeat the reconciler pings at the same time, "
            "100 at most (services/node_reachability.py, #23943)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RESTART_CHURN_WINDOW_S",
        type=int,
        default=600,
        description=(
            "Seconds a managed autobot/slm-agent service is reported as CURRENTLY churning after "
            "its last observed n_restarts increase, for node-status degrade purposes. Must clear "
            "health_collector's own 300s discovery-cache TTL by a comfortable margin — a shorter "
            "window only fires on the beat that happens to land on a cache refresh "
            "(services/reconciler.py, #14465)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REMEDIATION_TRACKER_EXPIRY_S",
        type=int,
        default=1800,
        description=(
            "Seconds a non-exhausted remediation attempt tracker may sit with no NEW attempt "
            "before its count is forgiven. Clamped strictly above REMEDIATION_COOLDOWN plus a "
            "reconcile-tick margin — a lower value forgives an attempt in the same instant one "
            "becomes due, so count could never exceed 1 (services/reconciler.py, #14465)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REMEDIATION_PLAYBOOK_TIMEOUT_S",
        type=int,
        default=180,
        description=(
            "Wall-clock ceiling on the ansible-playbook subprocess _restart_service_via_ansible "
            "launches. Previously unbounded — a hung SSH connection or stuck remote task blocked "
            "remediation for a node indefinitely. manage-service.yml (the only playbook this call "
            "path runs) is a single-host, single-service restart that normally completes in "
            "seconds; 180s stays comfortably below REMEDIATION_COOLDOWN (300s) while giving "
            "generous headroom (services/reconciler.py, services/playbook_executor.py, #14524)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UPDATE_CODE_SOURCE_GIT_TIMEOUT_S",
        type=int,
        default=30,
        description=(
            "Per-command timeout for the git checkout/fetch/reset subcommands "
            "PlaybookExecutor._update_code_source runs before every playbook. On expiry the "
            "WHOLE process group is killed (not just git's own pid), since git can leave an "
            "ssh/credential-helper child holding the output pipes open "
            "(services/playbook_executor.py, #14524)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UPDATE_CODE_SOURCE_REV_PARSE_TIMEOUT_S",
        type=int,
        default=10,
        description=(
            "Timeout for the best-effort 'git rev-parse --short HEAD' traceability log "
            "PlaybookExecutor._update_code_source runs after a successful sync "
            "(services/playbook_executor.py, #14524)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SERVICE_RESTART_PLAYBOOK_TIMEOUT_S",
        type=int,
        default=180,
        description=(
            "Wall-clock ceiling on _restart_service_via_ansible when it restarts an arbitrary "
            "ServiceCategory.AUTOBOT unit (_remediate_failed_service). Unset, it follows "
            "AUTOBOT_REMEDIATION_PLAYBOOK_TIMEOUT_S. A Type=oneshot unit that legitimately runs for "
            "minutes (autobot-pg-backup.service.j2 declares TimeoutStartSec=1800) is stopped by it; "
            "a longer value lengthens the pass for every other node "
            "(services/reconciler.py, #14524, #14570)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLAYBOOK_KILL_GRACE_S",
        type=float,
        default=5.0,
        description=(
            "Grace period between SIGTERM and SIGKILL when killing a timed-out playbook "
            "subprocess's whole process group. Long enough for ansible-playbook / a forked ssh "
            "child to unwind cleanly; short enough that a wedged process does not itself become "
            "an unbounded second wait (services/process_group.py KILL_GRACE_S, #14524, #19475)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MAX_ATTEMPTS_REFUSAL_BROADCAST_INTERVAL_S",
        type=int,
        default=3600,
        description=(
            "How often to re-broadcast that a node is still at MAX_REMEDIATION_ATTEMPTS. "
            "Once exhausted, last_attempt freezes and this refusal is refused again on every "
            "reconcile pass forever — unthrottled, that is once per reconcile_interval "
            "(services/reconciler.py, #14465)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLAYBOOK_FAILURE_TAIL_CHARS",
        type=int,
        default=500,
        description=(
            "How many characters of a failed playbook's output to fall back to when no "
            "failed task can be parsed out of it. Taken from the END of the run: ansible "
            "opens with its banner, so a head slice returns deprecation warnings and hides "
            "the failure (services/ansible_utils.py, #14298)."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYNC_POST_CMD_TIMEOUT_S",
        type=int,
        default=300,
        description=(
            "Seconds a code-sync post-sync command may run before it is abandoned. "
            "It covers a dependency install, so the ceiling depends on link speed "
            "and wheel availability rather than on anything fixed "
            "(services/sync_orchestrator.py, #14275)."
        ),
        component="backend",
    )
)
