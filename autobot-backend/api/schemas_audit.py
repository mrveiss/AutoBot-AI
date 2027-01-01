# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Response models of the audit-log query API (``api/audit.py``)."""

from typing import Annotated, Dict, List, Optional

from pydantic import BaseModel, Field, StringConstraints

from autobot_shared.env_utils import env_int_clamped
from type_defs.common import Metadata

#: The longest reason for accepting audit findings (#23983).
MAX_ACCEPTANCE_REASON_CHARS = env_int_clamped("AUTOBOT_AUDIT_ACCEPT_MAX_REASON_CHARS", 1000, min_v=1)


class AuditEntryResponse(BaseModel):
    """One audit row, as ``AuditEntry.to_response_dict`` sends it (#20173).

    ``timestamp`` is epoch SECONDS; the operation's data is in ``details``.
    ``result`` is the canonical audit event's ``outcome`` (``services/audit/taxonomy.py``),
    an open string: operation rows say success/denied/failed/error/attempted, identity
    rows add verified/backup-code and more. It is never narrowed to a Literal, which
    would turn one off-vocabulary row into a 500 for the whole query.

    ``user_id`` is the stored actor (a user id, ``service:<caller>`` or ``system``); ``user_name`` is that user's
    display name resolved at read time, absent when the actor is not a user row (#22338).
    """

    id: str
    timestamp: float
    date: str
    operation: str
    result: str
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    ip_address: Optional[str] = None
    session_id: Optional[str] = None
    user_role: Optional[str] = None
    resource: Optional[str] = None
    vm_source: Optional[str] = None
    vm_name: Optional[str] = None
    details: Metadata
    performance_ms: Optional[float] = None


class AuditQueryResponse(BaseModel):
    """Audit log query response."""

    success: bool
    total_returned: int
    has_more: bool
    entries: List[AuditEntryResponse]
    query: dict


class AuditIntegrityFinding(BaseModel):
    """One finding of an audit-chain verification, positioned at the ``chain_seq`` where it was found (#17219)."""

    kind: str
    seq: int
    detail: str = ""


class AuditAcceptedFinding(AuditIntegrityFinding):
    """A finding an administrator accepted through an approval (#23983): it does not fail the verification."""

    reason: str
    proposed_by: str
    accepted_by: str
    accepted_at: str
    approval_id: str


class AuditIntegrityReport(BaseModel):
    """The result of one audit-chain verification (``services/audit/integrity.py``)."""

    ok: bool
    checked_at: str
    rows_checked: int
    chain_started: bool
    head_seq: int
    head_hash: Optional[str] = None
    pre_chain_count: int
    unchained_count: int
    from_seq: int
    findings: List[AuditIntegrityFinding]
    tail_check: str
    mark_rebuilt_at: Optional[str] = None
    finding_counts: Dict[str, int]
    accepted_findings: List[AuditAcceptedFinding] = Field(default_factory=list)
    accepted_counts: Dict[str, int] = Field(default_factory=dict)


class AuditIntegrityStatus(BaseModel):
    """The last recorded verification of any process (None before the first) and the chain's current head."""

    last_result: Optional[AuditIntegrityReport] = None
    head_seq: int
    head_hash: Optional[str] = None


class AuditIntegrityRequest(BaseModel):
    """Body of the verify route: where to start (default: the genesis)."""

    from_seq: Optional[int] = Field(default=None, ge=1, le=2**62)


class AuditAcceptanceRequest(BaseModel):
    """Body of the acceptance proposal: why the open findings are known (#23983)."""

    reason: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=MAX_ACCEPTANCE_REASON_CHARS, pattern=r"^[^\x00]*$"
        ),
    ]


class AuditAcceptanceResponse(BaseModel):
    """The pending approval an acceptance proposal made."""

    approval_id: str
    status: str
    finding_count: int
    #: Open findings no acceptance can take; they stay open.
    not_acceptable_count: int
