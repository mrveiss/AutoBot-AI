# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared file-size core gives the Python checker the ratchet verdicts it always had (#22550).

Lives apart from ``python_file_size_ratchet_test.py``, which sits at the 600-line limit.
"""

import importlib.util

import pytest
from repo_tests._paths import repo_root


@pytest.fixture(scope="module")
def hook():
    spec = importlib.util.spec_from_file_location(
        "check_python_file_size", repo_root() / "scripts/check_python_file_size.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_checker_verdicts_on_a_fixture_table_python(hook, monkeypatch):
    monkeypatch.setitem(hook.KNOWN_LARGE, "zz_fixture/old.py", 700)
    assert "over its recorded ceiling of 700" in hook.verdict("zz_fixture/old.py", 701)  # grandfathered file that grew
    assert hook.verdict("zz_fixture/old.py", 700) is None  # at the ceiling
    assert hook.verdict("zz_fixture/old.py", 650) is None  # under the ceiling is not a failure
    assert hook.verdict("zz_fixture/new.py", hook.MAX_LINES) is None
    assert f"{hook.MAX_LINES + 1} lines" in hook.verdict(
        "zz_fixture/new.py", hook.MAX_LINES + 1
    )  # new file over the limit
