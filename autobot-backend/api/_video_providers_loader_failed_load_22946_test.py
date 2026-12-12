# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A video providers file that failed to load is never executed again, and no other candidate runs (#22946)."""

import sys

import pytest

from api import _video_providers_loader as loader


@pytest.fixture
def restore_loader_state(monkeypatch):
    saved = sys.modules.get(loader._MODULE_NAME)
    monkeypatch.setattr(loader, "_loaded", False)
    monkeypatch.setattr(loader, "_cached", None)
    yield
    if saved is None:
        sys.modules.pop(loader._MODULE_NAME, None)
    else:
        sys.modules[loader._MODULE_NAME] = saved


def test_the_first_failure_is_final(restore_loader_state, tmp_path, monkeypatch):
    bad, good = tmp_path / "bad.py", tmp_path / "good.py"
    bad_counter, good_counter = tmp_path / "bad.txt", tmp_path / "good.txt"
    bad.write_text(
        f"from pathlib import Path\nPath({str(bad_counter)!r}).open('a').write('x')\nraise RuntimeError('boom')\n",
        encoding="utf-8",
    )
    good.write_text(f"from pathlib import Path\nPath({str(good_counter)!r}).open('a').write('x')\n", encoding="utf-8")
    monkeypatch.setattr(loader, "_candidate_paths", lambda: [bad, good])

    assert loader.load_video_providers() is None
    assert loader.load_video_providers() is None
    assert bad_counter.read_text(encoding="utf-8") == "x", "the failed file executed more than once"
    assert not good_counter.exists(), "a second candidate must not execute under the same module name"
    assert sys.modules[loader._MODULE_NAME] is None
