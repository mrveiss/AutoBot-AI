# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which content of an approval a decision is about (#23882).

The version is a digest of what a person reads, computed from the row itself, so no writer has to remember
to raise a counter. A decision binds it by putting the same column values in the WHERE of the UPDATE that
claims the row: whatever changed them since, the UPDATE matches nothing.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sqlalchemy import JSON, or_

from models.approval import Approval
from services.approval_record_fields import payload_hash_of

#: The columns a person reads before deciding. ``status`` is part of the version too, see ``SeenContent``.
_SHOWN = ("title", "description", "approval_type", "context", "risk_tier")


def content_version(approval: Any) -> str:
    """The version of *approval* as shown: equal content and status give an equal version."""
    return payload_hash_of({name: getattr(approval, name, None) for name in (*_SHOWN, "status")})


def _still(name: str, value: Any) -> Any:
    """The clause that holds while column *name* still has *value*."""
    column = getattr(Approval, name)
    if value is None:
        # A JSON column stores ``None`` as a JSON null, other rows hold SQL NULL; both mean "nothing".
        return or_(column.is_(None), column == JSON.NULL) if name == "context" else column.is_(None)
    return column == deepcopy(value)


@dataclass(frozen=True)
class SeenContent:
    """The content one decision was taken on, as clauses for the claiming UPDATE.

    ``from_status`` is set only when the caller named a version, which includes the status it was shown.
    Without one, a resubmit that changes nothing does not turn the decision away.
    """

    version: str
    clauses: tuple
    from_status: str | None

    @classmethod
    def of(cls, approval: Any, *, named: bool) -> "SeenContent":
        clauses = tuple(_still(name, getattr(approval, name, None)) for name in _SHOWN)
        return cls(content_version(approval), clauses, approval.status if named else None)


class ApprovalContentChanged(Exception):
    """The approval is not as the decider read it; ``approval`` is the row as it is now.

    Not a ``ValueError``: the routes answer those with a 400, and this is a 409 that carries the new content.
    """

    def __init__(self, approval: Any) -> None:
        super().__init__("the approval changed after it was read")
        self.approval = approval
