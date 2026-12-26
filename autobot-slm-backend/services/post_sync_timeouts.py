# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env-backed ceilings for post-sync work (#14275, #17455).

Its own module so ``services/sync_orchestrator.py`` can read the post-sync ceiling without
importing the recorder (and with it the ORM model), and so there is one definition of each.
"""

from autobot_shared.env_utils import env_int, env_int_clamped

# Seconds a post-sync command may run before it is abandoned (#14275). A `pip install` on a
# slow link takes far longer than a service restart, so an operator can raise it.
POST_SYNC_TIMEOUT_S = env_int("AUTOBOT_SYNC_POST_CMD_TIMEOUT_S", 300)

# Seconds an optional step (#23661: the media libraries) may run. Longer than the required ceiling,
# because nothing waits on its success: a slow first install finishes instead of being retried forever.
# At least 1: to the `timeout` command a 0 means no limit, to the SSH connection and the component sync none left.
OPTIONAL_POST_SYNC_TIMEOUT_S = env_int_clamped("AUTOBOT_SYNC_OPTIONAL_CMD_TIMEOUT_S", 900, min_v=1)
# The connection waits longer than the node's own limit, so the step has ended before a restart follows it.
OPTIONAL_POST_SYNC_SSH_TIMEOUT_S = OPTIONAL_POST_SYNC_TIMEOUT_S + 60

# Seconds a role sync request waits for the work before it answers "running" (#23661). Below the browser's
# 30 s request limit, so a long sync is followed by its run_id instead of being reported as failed.
ROLE_SYNC_RESPONSE_WAIT_S = env_int("AUTOBOT_SYNC_ROLE_RESPONSE_WAIT_S", 15)

# Seconds one `sudo -n systemctl restart` may take before it is recorded as failed (#17455).
# Env-backed because a heavy unit on a slow node legitimately takes longer.
RESTART_TIMEOUT_S = env_int("AUTOBOT_SYNC_RESTART_TIMEOUT_S", 60)
