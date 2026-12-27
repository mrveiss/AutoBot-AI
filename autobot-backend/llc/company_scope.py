# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one comparison of a row's company with the company somebody acts for (#15924).

``llc.deps.load_authorized`` needs a ``TenantContext``, which only the user routes have. The agent routes, the
tools and the services hold a company id instead, so each compared by hand. This takes just the id. What a
mismatch means (a 404, a tool error, an empty list) stays with the caller; whether it is one is decided here.

It imports nothing from the package, so every layer can use it.
"""

from __future__ import annotations

from typing import Any


def belongs_to_company(row: Any, company_id: object, *, column: str = "company_id") -> bool:
    """Whether *row* exists and is the company's. No row, or no company to compare with, is never a match.

    Both sides are compared as text: some models keep the company as a UUID and some as a string (#14312).
    """
    if row is None or company_id is None:
        return False
    return str(getattr(row, column)) == str(company_id)
