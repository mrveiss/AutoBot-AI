# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real ``ChatHistoryManager`` reading a scripted store, with messages in the shape it writes (#23911)."""

from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import AsyncMock

from chat_history import ChatHistoryManager


def stored_message(message_id: str, text: str, sender: str = "user") -> Dict[str, Any]:
    """One message as the manager persists it: its identifier is under ``id``."""
    writer = ChatHistoryManager.__new__(ChatHistoryManager)
    return writer._build_message_dict(sender, text, "message", None, None, message_id=message_id)


def history_over(*messages: Dict[str, Any], default_limit: int = 1) -> ChatHistoryManager:
    """A manager whose store holds *messages*; a read that names no limit gets only the newest *default_limit*."""
    manager = ChatHistoryManager.__new__(ChatHistoryManager)
    manager.load_session = AsyncMock(return_value=list(messages))
    manager.context_manager = SimpleNamespace(calculate_retrieval_limit=lambda model_name=None: default_limit)
    return manager


def request_for(history: ChatHistoryManager) -> SimpleNamespace:
    """A request whose app holds *history*, so the route resolves it as it does in the server."""
    state = SimpleNamespace(chat_history_manager=history)
    return SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace())
