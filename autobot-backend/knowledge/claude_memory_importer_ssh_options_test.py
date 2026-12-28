# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22000: an ssh option whose value is a separate token no longer hides the `user@host` target."""

import time

import pytest

from knowledge.claude_memory_importer import _SSH_TARGET_RE


@pytest.mark.parametrize(
    "text",
    [
        "ssh -p 22 user@host.example",
        "ssh -i key.pem user@host.example",
        "ssh -o StrictHostKeyChecking=no -J jump user@host.example",
        "ssh -l bob -F cfg user@host.example",
        "ssh -p22 user@host.example",
        "ssh -A -v user@host.example",
        "ssh user@host.example",
    ],
)
def test_the_target_is_found_behind_every_option_form(text):
    assert _SSH_TARGET_RE.search(text)


@pytest.mark.parametrize("text", ["ssh -p 22 host", "ssh host", "ssh -p 22", "scp -p 22 user@host"])
def test_existing_misses_stay_misses(text):
    assert not _SSH_TARGET_RE.search(text)


def test_a_valued_flag_run_is_linear():
    for text in ("ssh " + "-p 1 " * 50_000 + "z", "ssh " + "-p -p " * 50_000 + "z"):
        start = time.perf_counter()
        _SSH_TARGET_RE.search(text)
        assert time.perf_counter() - start < 2.0
