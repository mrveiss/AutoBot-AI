# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A script that failed to load is never executed a second time in the same process (#22946)."""

import sys

import pytest

from utils import infra_script_loader


@pytest.fixture
def scripts_dir(tmp_path, monkeypatch):
    scripts = tmp_path / "shared" / "scripts"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(infra_script_loader, "infrastructure_dir", lambda fallback_root=None: tmp_path)
    yield scripts
    sys.modules.pop("infra_script_boom", None)


def test_a_failed_script_raises_once_then_import_error_without_running_again(scripts_dir, tmp_path):
    counter = tmp_path / "executions.txt"
    body = f"from pathlib import Path\nPath({str(counter)!r}).open('a').write('x')\nraise RuntimeError('boom')\n"
    (scripts_dir / "boom.py").write_text(body, encoding="utf-8")

    with pytest.raises(RuntimeError):
        infra_script_loader.load_infra_script("boom.py")
    for _ in range(2):
        with pytest.raises(ImportError):
            infra_script_loader.load_infra_script("boom.py")
    assert counter.read_text(encoding="utf-8") == "x", "the failed script executed more than once"
    assert sys.modules["infra_script_boom"] is None


def test_a_script_that_loads_is_cached_and_runs_once(scripts_dir, tmp_path):
    counter = tmp_path / "ok_executions.txt"
    body = f"from pathlib import Path\nPath({str(counter)!r}).open('a').write('x')\nVALUE = 7\n"
    (scripts_dir / "boom.py").write_text(body, encoding="utf-8")

    first = infra_script_loader.load_infra_script("boom.py")
    assert infra_script_loader.load_infra_script("boom.py") is first
    assert counter.read_text(encoding="utf-8") == "x"
