# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM group the pre-push hook makes collects its ``api`` package cleanly (#18475).

The other half of ``repo_tests/prepush_splits_the_backends_16069_test.py``, here so CI collects the SLM
test with the SLM's own environment (#16394). The split and the session are that file's, not copies.
"""

from __future__ import annotations

from repo_tests.prepush_splits_the_backends_16069_test import (
    _BACKEND_API_TEST,
    _SLM_API_TEST,
    _collect_only_session,
    _split,
)


def test_the_slm_group_the_hook_makes_collects_its_api_cleanly() -> None:
    groups = _split([_BACKEND_API_TEST, _SLM_API_TEST])
    assert groups["slm_py_tests"] == [_SLM_API_TEST]

    done = _collect_only_session(groups["slm_py_tests"])
    assert done.returncode == 0, f"the SLM group did not collect:\n{done.stdout}\n{done.stderr}"
