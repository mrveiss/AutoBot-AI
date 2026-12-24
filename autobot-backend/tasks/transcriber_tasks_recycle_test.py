# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker child with a hung engine exits before its task returns, so it takes no further work (#23121)."""

import os

import pytest

from media.audio import pipeline
from tasks import transcriber_tasks


@pytest.mark.parametrize(("hung", "expected"), [(True, [os.EX_SOFTWARE]), (False, [])])
def test_the_child_exits_at_once_only_when_the_engine_is_hung(monkeypatch, hung, expected):
    exits = []
    monkeypatch.setattr(pipeline, "whisper_engine_hung", lambda: hung)
    monkeypatch.setattr(transcriber_tasks.os, "_exit", exits.append)
    monkeypatch.setattr(transcriber_tasks.logging, "shutdown", lambda: None)

    transcriber_tasks._recycle_if_engine_hung()

    assert exits == expected
