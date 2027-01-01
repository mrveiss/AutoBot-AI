# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The entries a knowledge removal proposal lists, and how its text and audit name them (#21383).

An entry is ``[kind, id, fingerprint]``. Every approved removal is held to this list: an entry goes only while it
still has the fingerprint it was listed with (``delete_fact_as_listed``), and one that stays is named.
"""

from __future__ import annotations

from typing import Any

from autobot_shared.env_utils import env_int_clamped

#: The kind of an entry that is a whole fact.
FACT = "fact"
#: How many ids the approver's description and the outcome comment name; the plan and the audit carry all.
PREVIEW_IDS = 5
#: Most entries one proposal lists; the answer and the description say how many more there are.
PROPOSAL_MAX: int = env_int_clamped("AUTOBOT_KB_MAINTENANCE_PROPOSAL_MAX", 500, 1, 10_000)
#: Ids per list in an audit entry.
_AUDIT_CHUNK = 100


def first_entries(entries: list[list[str]]) -> tuple[list[list[str]], int]:
    """The entries one proposal lists, and how many more there are."""
    listed = entries[:PROPOSAL_MAX]
    return listed, len(entries) - len(listed)


def are_entries(value: Any) -> bool:
    """Whether *value* has the shape of a proposal's list of entries."""
    return isinstance(value, list) and all(
        isinstance(entry, list) and len(entry) == 3 and all(isinstance(part, str) for part in entry) for entry in value
    )


def prints_of(entries: list[list[str]], kind: str) -> dict[str, str]:
    """The ids of one kind, each with the fingerprint it was approved with."""
    return {ident: fingerprint for k, ident, fingerprint in entries if k == kind}


def named(ids: list[str]) -> str:
    return ", ".join(ids[:PREVIEW_IDS]) + (", ..." if len(ids) > PREVIEW_IDS else "")


def left_text(ids: list[str]) -> str:
    """The sentence of the outcome comment about the entries that stayed."""
    return f" Left as they are: {len(ids)} ({named(ids)})." if ids else ""


def audit_lists(ids: list) -> list[list]:
    """*ids* in the short lists an audit entry holds."""
    return [ids[start : start + _AUDIT_CHUNK] for start in range(0, len(ids), _AUDIT_CHUNK)]
