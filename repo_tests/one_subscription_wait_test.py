# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Subscription messages are waited for in one place: ``autobot_shared/redis_subscription.py`` (#24624).

Refused in every tracked Python file outside tests: a ``.listen()`` without arguments, which is a pub/sub
``listen``, and a pubsub's own ``get_message`` anywhere but in the helper.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, make_repo
from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import tracked_paths

_HELPER = "autobot_shared/redis_subscription.py"

#: Below this the enumeration is broken and the sweep proves nothing.
_FLOOR = 1000


def _receiver_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _refused_call(call: ast.Call, path: str) -> bool:
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "listen":
        return not call.args and not call.keywords
    if call.func.attr != "get_message" or path == _HELPER:
        return False
    waits = any(keyword.arg in ("timeout", "ignore_subscribe_messages") for keyword in call.keywords)
    return waits or "pubsub" in _receiver_name(call.func.value).lower()


def _production(root: Path) -> list[str]:
    paths = tracked_paths(root, "*.py")
    return [p for p in paths if not is_test_filename(p) and "tests" not in p.split("/")[:-1]]


def _offences(root: Path) -> list[str]:
    found = []
    for path in _production(root):
        text = (root / path).read_text(encoding="utf-8")
        if "listen" not in text and "get_message" not in text:
            continue
        found += [
            f"{path}:{node.lineno}"
            for node in ast.walk(parse(text, filename=path))
            if isinstance(node, ast.Call) and _refused_call(node, path)
        ]
    return found


def test_no_subscriber_waits_on_its_own():
    offences = _offences(repo_root())

    assert not offences, f"wait with {_HELPER} (subscription_messages or its _sync twin): {offences}"


def test_the_sweep_saw_the_tree():
    paths = _production(repo_root())

    assert len(paths) > _FLOOR
    assert {_HELPER, "autobot-backend/services/trigger_service.py", "autobot_shared/message_bus.py"} <= set(paths)


def _planted(tmp_path: Path, path: str, line: str) -> list[str]:
    root = make_repo(tmp_path / "repo")
    planted = root / path
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(f"async def serve(pubsub, bus, sock):\n    {line}\n", encoding="utf-8")
    git(root, "add", "-A")
    return _offences(root)


@pytest.mark.parametrize(
    "line",
    [
        "async for m in pubsub.listen(): pass",
        "for m in self._pubsub.listen(): pass",
        "await pubsub.get_message()",
        "await channel.get_message(timeout=1.0)",
        "await redis.pubsub().get_message(ignore_subscribe_messages=True)",
    ],
    ids=["async-listen", "sync-listen", "bare-get", "timed-get", "fresh-pubsub-get"],
)
def test_a_planted_wait_is_refused(tmp_path, line):
    assert _planted(tmp_path, "service.py", line) == ["service.py:2"]


@pytest.mark.parametrize(
    "path,line",
    [
        ("service.py", "sock.listen(5)"),
        ("service.py", "await bus.get_message('id-1')"),
        ("service.py", "async for m in subscription_messages(pubsub): pass"),
        ("service_test.py", "async for m in pubsub.listen(): pass"),
        ("tests/helpers/stand_in.py", "await pubsub.get_message(timeout=1)"),
        (_HELPER, "await pubsub.get_message(timeout=1)"),
    ],
    ids=["socket", "message-by-id", "helper-use", "test-file", "test-helper", "the-helper"],
)
def test_what_is_not_a_second_wait_passes(tmp_path, path, line):
    assert _planted(tmp_path, path, line) == []
