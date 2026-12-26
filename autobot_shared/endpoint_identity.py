# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An endpoint URL with every credential masked, to tell endpoints apart without holding a secret (#23834).

Two accounts on one endpoint give the same value on purpose: the user name is masked as well as the password,
because a key often sits there (``https://<key>@host``).
"""

from __future__ import annotations

from autobot_shared.secret_redaction import (
    REDACTED_PLACEHOLDER,
    MatchPolicy,
    redact_schemeless_userinfo,
    redact_url_credentials,
    redact_url_userinfo,
)


def endpoint_without_credentials(url: str) -> str | None:
    """*url* with its userinfo and credential-named query values masked; None when it cannot be parsed."""
    try:
        masked = redact_url_userinfo(redact_schemeless_userinfo(url), mask_username=True)
        cleaned = redact_url_credentials(masked, MatchPolicy.BROAD)
    except (TypeError, ValueError):
        return None
    return None if cleaned == REDACTED_PLACEHOLDER else cleaned
