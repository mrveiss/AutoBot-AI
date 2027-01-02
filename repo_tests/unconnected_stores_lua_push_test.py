# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A queue a Lua script pushes to is judged like any other pushed queue (#24370)."""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests._unconnected_gate_fixtures import _WIRED, _fired

#: A queue module that pushes through a script: KEYS[2] gets the entry that leaves KEYS[1].
_MODULE = """DONE = "planted:done"
SCRIPT = '''
redis.call('LPOS', KEYS[1], ARGV[1])
redis.call('LPUSH', KEYS[2], ARGV[1])
'''


async def put(r, x):
    await r.eval(SCRIPT, 2, "planted:taken", DONE, x)
"""
_QUEUE = {"autobot-backend/services/planted_queue.py": _MODULE}
_FINDING = "queue:autobot-backend/services/planted_queue.py:planted:done"


def _queue_findings(tmp_path: Path, files: dict[str, str]) -> set[str]:
    return {finding for finding in _fired(tmp_path, {**files, **_WIRED}) if finding.startswith("queue:")}


def test_a_key_pushed_by_a_script_and_never_read_is_reported(tmp_path: Path) -> None:
    assert _queue_findings(tmp_path, _QUEUE) == {_FINDING}


@pytest.mark.parametrize(
    ("label", "files"),
    [
        ("read by a consumer", {**_QUEUE, "scripts/w.py": 'x = await r.brpop("planted:done")\n'}),
        (
            "taken off by a script of the same file",
            {
                "autobot-backend/services/planted_queue.py": _MODULE
                + "\nTAKE = \"redis.call('LREM', KEYS[1], 1, ARGV[1])\"\n"
                + "\n\nasync def take(r, x):\n    await r.eval(TAKE, 1, DONE, x)\n"
            },
        ),
    ],
)
def test_a_key_a_script_pushes_and_something_takes_is_clean(tmp_path: Path, label: str, files: dict[str, str]) -> None:
    assert _queue_findings(tmp_path, files) == set(), label


def test_keys_a_call_unpacks_are_left_unjudged(tmp_path: Path) -> None:
    unpacked = _MODULE.replace('2, "planted:taken", DONE, x', "len(keys), *keys, x")

    assert _queue_findings(tmp_path, {"autobot-backend/services/planted_queue.py": unpacked}) == set()
