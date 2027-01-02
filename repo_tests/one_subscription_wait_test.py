# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Subscription messages are waited for in one place: ``autobot_shared/redis_subscription.py`` (#24624).

Refused in every tracked Python file outside tests: a ``.listen()`` without arguments, which is a pub/sub
``listen`` unless its object is named as a socket, and a pubsub's own ``get_message``, ``parse_response``
and ``run_in_thread`` anywhere but in the helper. What is not seen: these three on a pubsub whose name lacks
"pubsub" (``get_message`` with ``timeout`` or ``run_in_thread`` with ``sleep_time`` still is), a method
taken as a value or through ``getattr``, code in test files and in ``tests`` folders, and code that is not Python.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.isolated_git import git, make_repo
from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_HELPER = "autobot_shared/redis_subscription.py"

#: A pubsub's other ways to wait, each with the keywords that give it away under another name.
_OWN_WAITS = {
    "get_message": ("timeout", "ignore_subscribe_messages"),
    "parse_response": (),
    "run_in_thread": ("sleep_time",),
}


def _receiver_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _refused_call(call: ast.Call, path: str) -> bool:
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "listen":
        named_socket = _receiver_name(call.func.value).lower().split("_")[-1] in ("sock", "socket")
        return not named_socket and not call.args and not call.keywords
    if call.func.attr not in _OWN_WAITS or path == _HELPER:
        return False
    own_keyword = any(keyword.arg in _OWN_WAITS[call.func.attr] for keyword in call.keywords)
    return own_keyword or "pubsub" in _receiver_name(call.func.value).lower()


def _production(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []  # an empty tree: the reach floor raises the typed refusal
    return [p for p in paths if not is_test_filename(p) and "tests" not in p.split("/")[:-1]]


#: The floor on files examined: finding nothing is also what a broken sweep reports.
REACH = declare(
    "one-subscription-wait-sweep",
    discover=_production,
    floor=5150,  # mid-window: population 5324, window (5024, 5324); pins until it lands (#19676)
    growth=300,
    what="tracked non-test Python files, swept for a second way to wait on a subscription",
)


def _offences(root: Path, paths: list[str]) -> list[str]:
    found = []
    for path in paths:
        text = (root / path).read_text(encoding="utf-8")
        if not any(name in text for name in ("listen", *_OWN_WAITS)):
            continue
        found += [
            f"{path}:{node.lineno}"
            for node in ast.walk(parse(text, filename=path))
            if isinstance(node, ast.Call) and _refused_call(node, path)
        ]
    return found


def test_no_subscriber_waits_on_its_own():
    offences = _offences(repo_root(), REACH.examined(repo_root()))

    assert not offences, f"wait with {_HELPER} (subscription_messages or its _sync twin): {offences}"


def test_the_sweep_saw_the_tree():
    paths = REACH.examined(repo_root())

    assert {_HELPER, "autobot-backend/services/trigger_service.py", "autobot_shared/message_bus.py"} <= set(paths)


def _planted(tmp_path: Path, path: str, line: str) -> list[str]:
    root = make_repo(tmp_path / "repo")
    planted = root / path
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(f"async def serve(pubsub, bus, sock):\n    {line}\n", encoding="utf-8")
    git(root, "add", "-A")
    return _offences(root, _production(root))


@pytest.mark.parametrize(
    "line",
    [
        "async for m in pubsub.listen(): pass",
        "for m in self._pubsub.listen(): pass",
        "async for m in websocket_pubsub.listen(): pass",
        "await pubsub.get_message()",
        "await channel.get_message(timeout=1.0)",
        "await redis.pubsub().get_message(ignore_subscribe_messages=True)",
        "await self._pubsub.parse_response(block=True)",
        "pubsub.run_in_thread()",
        "channel.run_in_thread(sleep_time=1.0)",
    ],
    ids=[
        "async-listen",
        "sync-listen",
        "socket-pubsub-listen",
        "bare-get",
        "timed-get",
        "fresh-pubsub-get",
        "parse",
        "thread",
        "timed-thread",
    ],
)
def test_a_planted_wait_is_refused(tmp_path, line):
    assert _planted(tmp_path, "service.py", line) == ["service.py:2"]


@pytest.mark.parametrize(
    "path,line",
    [
        ("service.py", "sock.listen(5)"),
        ("service.py", "self._server_socket.listen()"),
        ("service.py", "await bus.get_message('id-1')"),
        ("service.py", "parser.parse_response(reply)"),
        ("service.py", "async for m in subscription_messages(pubsub): pass"),
        ("service_test.py", "async for m in pubsub.listen(): pass"),
        ("tests/helpers/stand_in.py", "await pubsub.get_message(timeout=1)"),
        (_HELPER, "await pubsub.get_message(timeout=1)"),
    ],
    ids=[
        "socket",
        "socket-default-backlog",
        "message-by-id",
        "other-parser",
        "helper-use",
        "test-file",
        "test-helper",
        "the-helper",
    ],
)
def test_what_is_not_a_second_wait_passes(tmp_path, path, line):
    assert _planted(tmp_path, path, line) == []
