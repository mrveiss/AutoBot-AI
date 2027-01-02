# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AutoBot Python SDK — typed async client for the AutoBot REST API.

Quick start::

    import asyncio
    from autobot_sdk import AutoBot

    async def main():
        async with AutoBot() as bot:
            sessions = await bot.sessions.list()
            print(sessions.data)  # noqa: print

    asyncio.run(main())

Auth: set AUTOBOT_API_TOKEN env var, or pass ``token=`` to AutoBot().

Base URL: AUTOBOT_BASE_URL, else AUTOBOT_BACKEND_HOST/AUTOBOT_BACKEND_PORT.
Resource paths are written without the ``/api`` root; the client adds it.
"""

from .autobot import AutoBot
from .client import API_PREFIX, AutoBotClient, api_path, default_base_url
from .defaults import DEFAULT_OFFSET, DEFAULT_PAGE_SIZE, DEFAULT_SEARCH_LIMIT
from .models import (
    AgentConfig,
    AgentConfigHealthCheck,
    AgentConfigOptions,
    AgentHealth,
    AnalyticsPerformance,
    AnalyticsUsage,
    ChatMessage,
    DataResponse,
    KnowledgeAddResult,
    KnowledgeEntries,
    KnowledgeEntry,
    KnowledgeIndexRunStatus,
    KnowledgeSearchResult,
    KnowledgeStats,
    Session,
    SessionCreate,
    SessionDelete,
    SessionDeleteFileHandling,
    SessionDeleteKbCleanup,
    SessionDeleteTerminalCleanup,
    SessionDeleteTranscriptCleanup,
    SessionList,
    SessionMessages,
    SessionUpdate,
)

__all__ = [
    "API_PREFIX",
    "AutoBot",
    "AutoBotClient",
    "api_path",
    "default_base_url",
    "DEFAULT_OFFSET",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_SEARCH_LIMIT",
    "AnalyticsPerformance",
    "AnalyticsUsage",
    "AgentConfig",
    "AgentConfigHealthCheck",
    "AgentConfigOptions",
    "AgentHealth",
    "ChatMessage",
    "DataResponse",
    "KnowledgeAddResult",
    "KnowledgeEntries",
    "KnowledgeEntry",
    "KnowledgeIndexRunStatus",
    "KnowledgeSearchResult",
    "KnowledgeStats",
    "Session",
    "SessionCreate",
    "SessionDelete",
    "SessionDeleteFileHandling",
    "SessionDeleteKbCleanup",
    "SessionDeleteTerminalCleanup",
    "SessionDeleteTranscriptCleanup",
    "SessionList",
    "SessionMessages",
    "SessionUpdate",
]
