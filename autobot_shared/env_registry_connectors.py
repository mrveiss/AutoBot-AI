# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Knowledge connector AUTOBOT_* environment variable registrations (#24246, #24390, #24392).

Sibling of ``env_registry_knowledge`` (at the 600-line ceiling), imported by ``env_registry`` itself like every
split module, so registration happens whenever it loads.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

#: The ONE default for ``AUTOBOT_SLACK_LOOKBACK_DAYS`` and what the Slack connector accepts of it (#24246).
SLACK_LOOKBACK_DEFAULT_DAYS = 7
SLACK_LOOKBACK_BOUNDS_DAYS = (0, 365)
#: The ONE default for ``AUTOBOT_NOTION_BLOCK_DEPTH`` and what the Notion connector accepts of it (#24390).
NOTION_BLOCK_DEPTH_DEFAULT = 5
NOTION_BLOCK_DEPTH_BOUNDS = (1, 20)
#: The ONE default for ``AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS`` and what is accepted of it (#24392).
UNVERSIONED_MARK_DEFAULT_SECONDS = 7200
UNVERSIONED_MARK_BOUNDS_SECONDS = (0, 86400)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLACK_LOOKBACK_DAYS",
        type=int,
        default=SLACK_LOOKBACK_DEFAULT_DAYS,
        description=(
            "Days before the last sync from which an incremental Slack connector run lists messages, so that an "
            "older message that was edited or newly answered is read again (knowledge/connectors/slack.py, #24246)."
        ),
        component="knowledge",
        range=SLACK_LOOKBACK_BOUNDS_DAYS,
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NOTION_BLOCK_DEPTH",
        type=int,
        default=NOTION_BLOCK_DEPTH_DEFAULT,
        description=(
            "Levels of blocks the Notion connector reads under a page; 1 is only the blocks directly under it "
            "(knowledge/connectors/notion.py, #24390)."
        ),
        component="knowledge",
        range=NOTION_BLOCK_DEPTH_BOUNDS,
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS",
        type=int,
        default=UNVERSIONED_MARK_DEFAULT_SECONDS,
        description=(
            "Seconds for which a connector run that resumes a cut-off one leaves out a source without a version "
            "that was already read; 0 reads every such source again (knowledge/connectors/sync_marks.py, #24392)."
        ),
        component="knowledge",
        range=UNVERSIONED_MARK_BOUNDS_SECONDS,
    )
)
