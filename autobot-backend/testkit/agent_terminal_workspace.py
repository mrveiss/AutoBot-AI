# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared fakes of the workspace tests (#23105): a chat history and the SSOT path config."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

#: A fixed id, never a random one: it is part of parametrize ids, which every xdist worker must collect identically.
COMPANY = "5b1f4c9e-3a7d-4e2b-9c60-8d2f7a1e4b35"
ALICE = "alice"


async def drain_event_loop(rounds: int = 50) -> None:
    """Yield to the event loop until everything runnable has run: ordering, not wall-clock time."""
    for _ in range(rounds):
        await asyncio.sleep(0)


def config_for(root):
    """The SSOT path config with *root* as the workspaces root (``None``: not configured)."""
    path = SimpleNamespace(workspaces_dir=str(root) if root else "", resolve=lambda value: Path(value))
    return SimpleNamespace(path=path)


class Chats:
    """The chat history reads the workspace needs: the chat's company and its owner."""

    def __init__(self, company, owner=ALICE):
        self._company, self._owner = company, owner

    async def get_session_company(self, session_id):
        if isinstance(self._company, Exception):
            raise self._company
        return self._company

    async def get_session_owner(self, session_id):
        return self._owner
