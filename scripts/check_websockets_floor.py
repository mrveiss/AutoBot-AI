#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guard: the shared constraint must keep ``websockets>=17.4`` (security floor, #23520).

websockets releases before 17.4 carry a published advisory. autobot-backend used to be
held at ``websockets<16`` because ``langgraph-sdk 0.4.2`` required ``websockets<16``
(#11030); ``langgraph-sdk>=0.4.17`` requires only ``websockets>=14``, so the cap is
gone and the constraint is now a floor. This guard fails fast when a requirement
admits a vulnerable release (for example a dependabot revert to the old ``<16`` range)
instead of leaving it to the CI security job.

Run from the repo root:  python3 scripts/check_websockets_floor.py
Exit 0 = compliant; exit 1 = the floor is missing or violated.

Security: reads repo files only; no network, no untrusted-input interpolation.
"""

from __future__ import annotations

import pathlib
import re
import sys

from packaging.requirements import Requirement

_BACKEND_REQ = pathlib.Path("constraints/shared.txt")
# Releases still affected (oldest supported through the newest affected); a safe requirement excludes all.
_VULNERABLE_VERSIONS = ("14.0", "15.0.1", "16.0", "17.3")
_FIXED_VERSION = "17.4"
_PKG = "websockets"


def _requirement_for(pkg: str, path: pathlib.Path) -> Requirement | None:
    """Return the parsed Requirement for ``pkg`` in ``path`` (bare name match), or None."""
    if not path.exists():
        return None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        if not re.match(rf"^{re.escape(pkg)}(\[|[<>=!~ ]|$)", line, re.IGNORECASE):
            continue
        try:
            req = Requirement(line)
        except Exception:
            continue
        if req.name.lower().replace("_", "-") == pkg.lower().replace("_", "-"):
            return req
    return None


def main() -> int:
    if not _BACKEND_REQ.exists():
        print(f"ERROR: {_BACKEND_REQ} not found — run from the repo root.", file=sys.stderr)
        return 1
    ws = _requirement_for(_PKG, _BACKEND_REQ)
    if ws is None:
        print(
            f"ERROR: {_BACKEND_REQ} declares no explicit '{_PKG}' requirement; it must carry >=17.4.", file=sys.stderr
        )
        return 1
    admitted = [v for v in _VULNERABLE_VERSIONS if ws.specifier.contains(v, prereleases=True)]
    if admitted or not ws.specifier.contains(_FIXED_VERSION, prereleases=True):
        print(
            f"ERROR: {_BACKEND_REQ} declares {_PKG} {ws.specifier}: it must admit {_FIXED_VERSION} and exclude "
            f"affected releases (admits {admitted or 'none'}; advisory fixed in 17.4). "
            f"Keep '{_PKG}>=17.4,<18'. See #23520.",
            file=sys.stderr,
        )
        return 1
    print(
        f"OK: {_PKG} {ws.specifier} in {_BACKEND_REQ} admits {_FIXED_VERSION} "
        "and no affected release (security floor held)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
