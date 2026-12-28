# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one JWT shape, found in linear time (#16688, #23632).

A JWT is three base64url segments joined by dots. The HEADER always opens ``eyJ`` (``alg`` is mandatory);
the PAYLOAD is anchored on the dot structure only, since a serializer emitting ``{ "sub"`` encodes to
``eyAi``. Used by ``secret_redaction`` and by the A2A PII pipeline, ``a2a/pii_pipeline.py`` (#23649)
(see docs/developer/REDACTION_BOUNDARY.md).

**The token is the ``jwt`` group, not the whole match.** A bare ``\\beyJ...`` search is retried after every
``-`` in a long run, and each try reads to the end of the run: quadratic on crafted input. So the match
starts only where a base64url run starts, walks to the first ``eyJ`` in it, and captures from there.

**The walk is possessive (``*+``).** A plain ``*`` over a group keeps one backtracking entry per character
walked, so memory grew with the run: about 300 MB for a 5,000,000-character one. Giving characters back
can never help: ``(?!\\beyJ)`` held at every position walked, and the ``jwt`` group must start with
``\\beyJ``. So the possessive walk finds the same tokens.
"""

from __future__ import annotations

import re

JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?!\beyJ)[A-Za-z0-9_-])*+"
    r"(?P<jwt>\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b)"
)
