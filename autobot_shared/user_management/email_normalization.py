# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one email normaliser for the user tables (#18395).

An email is compared and stored in this form, so ``Bob@Corp.com`` and its fullwidth spelling are one
account. Usernames are not routed through here: they are ASCII-only (``_USERNAME_PATTERN``) and
folded with ``lower()`` by ``schemas.user``.

SQL cannot run NFKC, so a lookup normalises its *input* and compares it with ``lower(column)``. That
matches every row written through this function; a legacy row stored in a compatibility form is the
one gap, and closing it is a data rewrite an operator approves (#17038), not a silent migration.
"""

import unicodedata


def normalize_email(email: str) -> str:
    """NFKC, then casefold, then strip: the stored and compared form of *email*."""
    return unicodedata.normalize("NFKC", email).casefold().strip()
