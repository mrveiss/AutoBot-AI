# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may follow the channel of an MCP resource: whoever may read the resource (#24551).

An API-layer module, beside the read routes whose rule it applies; the channel name and the record of
subscriptions are in ``services/mcp_resource_channels.py``. A channel with no record is refused.
"""

from functools import partial
from typing import Awaitable, Callable

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from live_event_manager import LiveEventManager, get_live_event_manager
from services.mcp_resource_channels import (
    CHANNEL_PREFIX,
    recorded_uri,
    register_file_watch_rule,
    renew_followed,
)

logger = get_logger(__name__)


async def _may_read(uri: str, user_payload: dict) -> bool:
    """The rule of the route that reads *uri*: file and git for administrators within their
    allow-lists, knowledge facts for whoever a search would serve them to."""
    scheme, _, rest = uri.partition("://")
    if scheme == "kb":
        kind, _, ident = rest.partition("/")
        if kind == "stats":
            return True
        if kind not in ("doc", "chunk") or not ident:
            return False
        from api.knowledge_mcp import _live_knowledge_base
        from api.knowledge_mcp_reads import readable_fact_content

        return await readable_fact_content(await _live_knowledge_base(), ident, user_payload) is not None
    if not is_admin_role(user_payload.get("role")):
        return False
    if scheme == "file":
        from api.filesystem_mcp import is_path_allowed

        return is_path_allowed(rest)
    if scheme == "git":
        from api.git_mcp import _allowed_resource

        _allowed_resource(uri)  # raises where the read route refuses
        return True
    return False


def read_check(uri: str, current_user: dict) -> Callable[[], Awaitable[bool]]:
    """The read rule of *uri* for this caller, asked by the subscription manager before it subscribes."""
    return partial(_may_read, uri, current_user)


async def keep_followed(live: LiveEventManager) -> None:
    """Renew the record of each resource a socket of this process follows, and watch its file.

    A record that no socket renews runs out, and the watch ends with it.
    """
    from api.filesystem_mcp import is_path_allowed
    from services.mcp_subscription_manager import get_mcp_subscription_manager

    register_file_watch_rule(is_path_allowed)
    for uri in await renew_followed(live.followed_channels(CHANNEL_PREFIX)):
        if uri.startswith("file://"):
            await get_mcp_subscription_manager().follow_recorded(uri)


def _keep_renewing() -> None:
    live = get_live_event_manager()
    live.relay.every_ping("mcp-followed", partial(keep_followed, live))


async def may_follow_mcp_channel(channel: str, user_payload: dict | None) -> bool:
    """Whether the caller may subscribe to *channel*. Unknown channels and errors are refused."""
    from services.mcp_subscription_manager import get_mcp_subscription_manager

    uri = await recorded_uri(channel) or get_mcp_subscription_manager().subscribed_uri(channel)
    if uri is None:
        return False
    try:  # no payload: authentication is switched off, as for every other channel
        if user_payload and not await _may_read(uri, user_payload):
            return False
    except Exception as exc:
        logger.info("Resource channel refused: %s", type(exc).__name__)
        return False
    await renew_followed([channel])  # only now that the caller passed the rule
    _keep_renewing()
    return True
