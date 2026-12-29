# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.terminal`` behaviour tests (#22754).

One set of collaborators for ``terminal_behaviour_test.py``, ``terminal_tools_behaviour_test.py`` and
``terminal_realtime_behaviour_test.py``, patched in at the names ``api/terminal.py`` uses, so no test reaches Redis,
a PTY, a shell or an SSH host. Admin and user authentication are overridden dependencies.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from api import terminal as terminal_api
from tests._behaviour_app import LEAK, behaviour_client, build_app

#: Where the terminal router is mounted in these tests.
BASE = "/api/terminal"
USER = {"username": "alice"}


class BrokenConfigs(dict):
    """A session-config store that fails on every access with the marker text, to drive each error boundary."""

    def get(self, *args, **kwargs):
        raise RuntimeError(LEAK)

    def items(self):
        raise RuntimeError(LEAK)

    def __setitem__(self, key, value):
        raise RuntimeError(LEAK)


def install_terminal_doubles(monkeypatch) -> SimpleNamespace:
    """Replace the session store, connections and secrets service; return the doubles."""
    manager = terminal_api.session_manager
    secrets = SimpleNamespace(
        setup_ssh_keys=AsyncMock(return_value={"keys_loaded": 2}), cleanup_session_keys=AsyncMock()
    )
    ns = SimpleNamespace(manager=manager, configs={}, secrets=secrets, monkeypatch=monkeypatch)
    monkeypatch.setattr(manager, "session_configs", ns.configs)
    monkeypatch.setattr(manager, "active_connections", {})
    monkeypatch.setattr(manager, "session_stats", {})
    monkeypatch.setattr(terminal_api, "get_terminal_secrets_service", lambda: secrets)
    return ns


def break_configs(ns: SimpleNamespace) -> None:
    """Make the next session-store access raise."""
    ns.monkeypatch.setattr(ns.manager, "session_configs", BrokenConfigs())


def break_connections(ns: SimpleNamespace) -> None:
    """Make the next connection lookup raise."""

    def boom(*args, **kwargs):
        raise RuntimeError(LEAK)

    ns.monkeypatch.setattr(ns.manager, "has_connection", boom)


def terminal_client(router, extra_overrides: dict | None = None):
    """A client for *router* with the user, admin and socket gates overridden (they are covered elsewhere)."""
    overrides = {terminal_api.get_current_user: lambda: USER, terminal_api.check_admin_permission: lambda: USER}
    overrides[terminal_api.require_ws_terminal] = lambda: None
    overrides.update(extra_overrides or {})
    return behaviour_client(build_app(router, BASE, overrides))
