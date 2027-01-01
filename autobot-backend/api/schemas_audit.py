# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Response models of the audit-log query API (``api/audit.py``)."""

from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from type_defs.common import Metadata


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
    #: What ``result`` counts as: one of the operation results, or ``other`` (``services/audit/outcome.py``).
    result_group: Optional[str] = None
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


class AuditTopOperation(BaseModel):
    """One of the most frequent operations among the counted rows."""

    operation: str
    count: int


class AuditTopActor(BaseModel):
    """One of the most active actors; ``user_name`` is absent when the actor is not a user row (#22338)."""

    user_id: str
    user_name: Optional[str] = None
    count: int


class AuditStatisticsFigures(BaseModel):
    """What the audit store counts for one time range and filter set (#21513).

    The per-result counts and ``other_count`` add up to ``total_entries``. ``success_rate`` is ``success_count`` as a
    percentage of the success, denied, failed and error rows; it is absent when there is none. ``attempted`` and
    ``other_count`` rows are in neither side of it. ``total_logged`` and ``total_failed`` are
    this process's write counters and ``entries_last_24h`` ignores the filters.
    """

    total_logged: int
    total_failed: int
    redis_available: bool
    entries_last_24h: Optional[int] = None
    total_entries: int
    success_count: int
    denied_count: int
    failed_count: int
    error_count: int
    attempted_count: int
    other_count: int
    success_rate: Optional[float] = None
    top_operations: List[AuditTopOperation]
    top_users: List[AuditTopActor]


class AuditStatisticsVm(BaseModel):
    """The node that answered."""

    vm_source: str
    vm_name: str


class AuditStatisticsResponse(BaseModel):
    """The store's counts for the asked time range and filters, and the node that counted them."""

    success: bool
    statistics: AuditStatisticsFigures
    vm_info: AuditStatisticsVm


class AuditIntegrityFinding(BaseModel):
    """One finding of an audit-chain verification, positioned at the ``chain_seq`` where it was found (#17219)."""

    kind: str
    seq: int
    detail: str = ""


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
    #: No shared result is available: this is the last run of one server process, which can be out of date.
    this_process_only: bool = False


class AuditIntegrityStatus(BaseModel):
    """The last recorded verification of any process (None before the first) and the chain's current head."""

    last_result: Optional[AuditIntegrityReport] = None
    head_seq: int
    head_hash: Optional[str] = None


class AuditIntegrityRequest(BaseModel):
    """Body of the verify route: where to start (default: the genesis)."""

    from_seq: Optional[int] = Field(default=None, ge=1, le=2**62)
