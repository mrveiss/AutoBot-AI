# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18098: the threat summary counts the same four severities on the shared ``Severity``.

The helper is compiled from ``api/security.py`` on its own: loading the module builds every route.
"""

import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.status_enums import Severity
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_SOURCE = Path(__file__).parent / "security.py"


class _Column:
    """A column stand-in: ``== value`` gives back the value the query filters on."""

    def __init__(self, seen: list):
        self._seen = seen

    def __eq__(self, value):
        self._seen.append(value)
        return value

    def __ge__(self, value):
        return value


def _load_counter(filtered: list):
    tree = ast.parse(_SOURCE.read_text(encoding="utf-8"))
    name = "_get_threat_severity_counts"
    function = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
    namespace = {
        "AsyncSession": object,
        "datetime": datetime,
        "Severity": Severity,
        "SlmSecurityEvent": SimpleNamespace(id=None, severity=_Column(filtered), timestamp=_Column([])),
        "select": MagicMock(),
        "func": MagicMock(),
    }
    exec(compile(ast.Module([function], []), str(_SOURCE), "exec"), namespace)  # noqa: S102 -- our own source
    return namespace[name]


@pytest.mark.asyncio
async def test_the_summary_keys_are_the_four_security_severities():
    filtered: list = []
    session = FakeAsyncSession(results=[FakeResult([n]) for n in (1, 2, 3, 4)])
    counts = await _load_counter(filtered)(session, datetime.now(timezone.utc))
    assert list(counts.items()) == [("low", 1), ("medium", 2), ("high", 3), ("critical", 4)]
    assert filtered == ["low", "medium", "high", "critical"]
