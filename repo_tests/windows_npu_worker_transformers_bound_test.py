# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#15298 -- the windows-npu-worker `transformers` pin must stay bounded.

Before #15298 this file carried a bare `transformers>=4.36.0`: a fresh resolve
could land on any 5.x release, including the one that dropped `resume_download`
(#15054, fixed everywhere else by pinning `>=5.15.1`/`>=5.16.1`). An unbounded
floor is not "not affected" -- it is one dependency bump away from being
affected, silently, on a file dependabot already reaches (#14562).

The fix exact-pinned this file. The pin is now `transformers==5.25.0`, raised
from 5.16.1 for CVE-2026-145808 (owner decision 2026-12-23, #23619). 5.25.0 is
statically checked only and NOT yet vetted on the Windows NPU host; that host
re-vet is owed in #19908. This guard fails if the pin regresses to a bare,
unbounded `>=` or drifts from the recorded version.
"""

from __future__ import annotations

import re

from repo_tests._paths import repo_root

_REPO_ROOT = repo_root()
_REQUIREMENTS = _REPO_ROOT / "autobot-npu-worker" / "resources" / "windows-npu-worker" / "requirements.txt"

_TRANSFORMERS_LINE = re.compile(r"^transformers\s*(?P<spec>[^#\n]*)", re.M)
_HAS_UPPER_BOUND = re.compile(r"(<=|<|==)\s*\d")


def _transformers_spec() -> str:
    text = _REQUIREMENTS.read_text(encoding="utf-8")
    match = _TRANSFORMERS_LINE.search(text)
    assert match, f"{_REQUIREMENTS}: declares no transformers requirement — this test names the wrong file"
    return match.group("spec").strip()


def test_the_file_still_declares_transformers():
    """A guard over nothing is worth nothing -- the source must exist and parse."""
    assert _transformers_spec(), f"{_REQUIREMENTS}: transformers has no specifier at all"


def test_the_transformers_pin_is_bounded():
    """A bare `>=` admits any future major -- the exact defect #15298 fixed.

    Any of `==`, `<`, `<=` bounds the resolve; a spec containing only `>=`/`>`
    (or no operator) does not and must fail here.
    """
    spec = _transformers_spec()
    assert _HAS_UPPER_BOUND.search(spec), (
        f"{_REQUIREMENTS}: transformers{spec} has no upper bound or exact pin — a fresh "
        "resolve can land on any future major release (#15298)"
    )


def test_the_pin_matches_the_recorded_version():
    """Pinned to the exact recorded version (#15298).

    Not a floor comparison: this file deliberately exact-pins, so drifting to a
    *different* exact version is worth catching even though it would still
    satisfy "bounded". 5.25.0 is statically checked, not host-vetted: the NPU
    host re-vet is owed in #19908.
    """
    assert _transformers_spec() == "==5.25.0", (
        f"{_REQUIREMENTS}: transformers{_transformers_spec()} no longer matches the recorded "
        "==5.25.0 pin (#15298) — if this is a deliberate bump, update this test's expectation "
        "alongside it"
    )
