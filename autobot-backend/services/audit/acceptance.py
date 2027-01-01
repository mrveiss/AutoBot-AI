# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit-chain findings an administrator has accepted (#23983).

An acceptance is one row of ``audit_chain_anchors``: the accepted findings by identity, the head at that
moment, the reason, who proposed and who approved, sealed with the chain key. ``integrity`` reads them in the
same snapshot as the rows and lists a matching finding apart. A row whose seal does not verify accepts nothing
and is itself a finding. No ``audit_logs`` row is read or written here. Only the approved action
(``services/audit_acceptance_action``) records one.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import func, select

from autobot_shared import audit_chain
from autobot_shared.audit_chain import Finding
from autobot_shared.user_management.models.audit_chain_anchor import ACCEPTANCE_KIND, AuditChainAnchor

#: Domain of the digest, so an acceptance can never carry the hash of a row.
_LABEL = b"autobot-audit-chain-acceptance:v1"
#: Acceptance rows read at a time.
_BATCH = 100


@dataclass(frozen=True)
class Accepted:
    """Who accepted a finding, when and why."""

    reason: str
    proposed_by: str
    accepted_by: str
    accepted_at: str
    approval_id: str


def as_record(finding: Finding) -> dict[str, Any]:
    """*finding* as a proposal and an acceptance keep it."""
    return {"kind": finding.kind, "seq": finding.seq, "state": finding.state, "detail": finding.detail}


def identity_of(record: dict[str, Any]) -> tuple[str, int, str]:
    """The identity of a kept finding."""
    return audit_chain.identity(Finding(record["kind"], record["seq"], record["detail"], record["state"]))


def _digest(content: Any) -> str:
    return hashlib.sha256(_LABEL + audit_chain.canonical_bytes(content)).hexdigest()


def _sealed_content(anchor: Any, key: bytes) -> dict[str, Any] | None:
    """The content of *anchor*, or None when its seal does not verify."""
    try:
        content = anchor.acceptance
        digest = _digest(content)
        sealed = audit_chain.same_digest(digest, anchor.hash) and audit_chain.same_digest(
            audit_chain.row_mac(key, digest), anchor.mac
        )
        return content if sealed and content["seq"] == anchor.seq else None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _unsealed_finding(anchor: Any) -> Finding:
    stored = (anchor.seq, anchor.acceptance, anchor.hash, anchor.mac, anchor.key_id)
    detail = f"acceptance {anchor.seq} does not verify under the key, so it accepts nothing"
    return Finding(audit_chain.ACCEPTANCE_INVALID, int(anchor.seq), detail, audit_chain.state_digest(*stored))


def _index(content: dict[str, Any], index: dict[tuple[str, int, str], Accepted]) -> None:
    names = ("reason", "proposed_by", "accepted_by", "accepted_at", "approval_id")
    who = Accepted(**{name: content[name] for name in names})
    index.update({identity_of(record): who for record in content["findings"]})


async def _anchors(session: Any):
    """Every acceptance row, oldest first."""
    after = 0
    while True:
        stmt = select(AuditChainAnchor).where(AuditChainAnchor.kind == ACCEPTANCE_KIND, AuditChainAnchor.seq > after)
        rows = (await session.execute(stmt.order_by(AuditChainAnchor.seq).limit(_BATCH))).scalars().all()
        if not rows:
            return
        for row in rows:
            yield row
        after = int(rows[-1].seq)


async def load_acceptances(
    session: Any, chain_key: Callable[[], tuple[bytes, str]]
) -> tuple[dict[tuple[str, int, str], Accepted], list[Finding]]:
    """``(what was accepted, by finding identity; a finding for each acceptance that does not verify)``."""
    index: dict[tuple[str, int, str], Accepted] = {}
    unsealed: list[Finding] = []
    async for anchor in _anchors(session):
        content = _sealed_content(anchor, chain_key()[0])
        if content is None:
            unsealed.append(_unsealed_finding(anchor))
        else:
            _index(content, index)
    return index, unsealed


async def add(session: Any, content: dict[str, Any], key: bytes, kid: str, pre_chain_count: int) -> int:
    """Seal *content* as the next acceptance row of *session* and return its number."""
    last = select(func.max(AuditChainAnchor.seq)).where(AuditChainAnchor.kind == ACCEPTANCE_KIND)
    seq = int((await session.execute(last)).scalar() or 0) + 1
    sealed = {**content, "seq": seq}
    digest = _digest(sealed)
    session.add(
        AuditChainAnchor(
            kind=ACCEPTANCE_KIND,
            seq=seq,
            hash=digest,
            mac=audit_chain.row_mac(key, digest),
            key_id=kid,
            pre_chain_count=pre_chain_count,
            acceptance=sealed,
        )
    )
    return seq
