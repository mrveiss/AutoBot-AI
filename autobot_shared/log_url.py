# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An address as it may stand in a log or a published event (#19225).

Apart from ``url_safety``, which imports nothing of AutoBot.
"""

from __future__ import annotations

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, redact_url_userinfo


def url_without_query(url: str) -> str:
    """*url* for a log or a published event: no query, no fragment, no userinfo.

    Everything after ``?`` or ``#`` goes, whatever the parameter is called: a search text sits
    in a consent page's own parameter as often as in ``q``. An ``@`` in the cut part may end a
    password with ``?`` or ``#`` in it, whose first half would stay; then nothing is shown.
    """
    bare = url.split("?", 1)[0].split("#", 1)[0]
    if "@" in url[len(bare) :]:
        return REDACTED_PLACEHOLDER
    return redact_url_userinfo(bare, mask_username=True)
