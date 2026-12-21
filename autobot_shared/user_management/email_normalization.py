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

Until that rewrite, a lookup also accepts the form SQL ``lower()`` gives such a row (``email_match_forms``),
so a row that matched before normalisation existed keeps matching (#23040).
"""

import unicodedata
from typing import Any

from sqlalchemy import func


def normalize_email(email: str) -> str:
    """NFKC, then casefold, then strip: the stored and compared form of *email*."""
    return unicodedata.normalize("NFKC", email).casefold().strip()


def email_match_forms(email: str) -> tuple[str, ...]:
    """Every form of *email* that ``lower(column)`` can hold for the same address: what a lookup compares against.

    The normalised form matches rows written through ``normalize_email``. SQL ``lower()`` cannot casefold or fold
    compatibility forms, so a legacy row (``Straße@corp.com`` is stored as ``straße@corp.com`` by ``lower()``,
    which the casefolded ``strasse@corp.com`` never equals) is matched by the plain ``lower()`` form of the input,
    as before #22503. Both are derived here, from the one normaliser, so Python and SQL agree on what is "the same".
    """
    return tuple(dict.fromkeys((normalize_email(email), email.lower(), email.strip().lower())))


def email_matches(column: Any, email: str) -> Any:
    """SQL predicate: *column* holds *email* in any form ``lower()`` can give it (``email_match_forms``, #23040).

    The one place a lookup compares an email column: user_service, the SLM SSO lookup and the person link.
    """
    return func.lower(column).in_(email_match_forms(email))
