# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC API key service — issue, revoke, validate (GH#8218)."""

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.api_key import LLCApiKey
from llc.models.enums import ActivityEventType

from .actor import audit, resolve_actor
from .base import LLCServiceBase

logger = logging.getLogger(__name__)

_KEY_PREFIX = "llc_"


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _build_key(agent_id: str, company_id: str, name: str, expires_at: Optional[datetime]) -> Tuple[LLCApiKey, str]:
    """Build an unsaved key record and its plaintext."""
    raw = _KEY_PREFIX + secrets.token_urlsafe(48)
    record = LLCApiKey(
        id=uuid.uuid4(),
        agent_id=agent_id,
        company_id=company_id,
        name=name,
        key_hash=_hash_key(raw),
        expires_at=expires_at,
        created_at=datetime.now(timezone.utc),
    )
    return record, raw


class ApiKeyService(LLCServiceBase):
    """Issue, revoke, and validate LLC agent API keys."""

    async def issue_key(
        self,
        session: AsyncSession,
        agent_id: str,
        company_id: str,
        name: str,
        expires_at: Optional[datetime] = None,
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
        audited: bool = True,
    ) -> Tuple[LLCApiKey, str]:
        """Create a new API key. Returns (record, plaintext). Plaintext shown once.

        ``expires_at`` (optional) sets a TTL backstop — after it passes the key
        is rejected by :meth:`validate_key` even if never explicitly revoked.
        The issue is audited under the acting user or agent (none: the system's act, #20101)
        unless ``audited=False`` (ephemeral scheduler run keys write no activity row).
        """
        record, raw = _build_key(agent_id, company_id, name, expires_at)
        session.add(record)
        if audited:
            await self._audit_issued(session, record, actor_user_id, actor_agent_id)
        await session.commit()
        await session.refresh(record)
        return record, raw

    async def _audit(
        self,
        session: AsyncSession,
        record: LLCApiKey,
        event: ActivityEventType,
        actor_user_id: Optional[str],
        actor_agent_id: Optional[str],
        *,
        after: dict,
    ) -> None:
        """Audit an issue or revoke in the caller's transaction; the key itself is never recorded."""
        actor = resolve_actor(actor_agent_id, actor_user_id)
        await audit(
            self.activity_log,
            session,
            company_id=record.company_id,
            actor_type=actor.type,
            actor_id=actor.id,
            event_type=event,
            entity_type="llc_api_key",
            entity_id=str(record.id),
            after={**after, "agent_id": record.agent_id},
            metadata=actor.metadata(),
        )

    async def _audit_issued(
        self, session: AsyncSession, record: LLCApiKey, actor_user_id: Optional[str], actor_agent_id: Optional[str]
    ) -> None:
        """Audit an issue in the caller's transaction."""
        await self._audit(
            session,
            record,
            ActivityEventType.API_KEY_ISSUED,
            actor_user_id,
            actor_agent_id,
            after={"name": record.name},
        )

    async def _audit_revoked(
        self, session: AsyncSession, record: LLCApiKey, actor_user_id: Optional[str], actor_agent_id: Optional[str]
    ) -> None:
        """Audit a revoke in the caller's transaction."""
        await self._audit(
            session,
            record,
            ActivityEventType.API_KEY_REVOKED,
            actor_user_id,
            actor_agent_id,
            after={"revoked_at": record.revoked_at.isoformat()},
        )

    @staticmethod
    async def _active_key(
        session: AsyncSession, agent_id: str, key_id: uuid.UUID, company_id: Optional[str]
    ) -> LLCApiKey:
        """The agent's unrevoked key, optionally company-scoped; ``KeyError`` when there is none."""
        conditions = [
            LLCApiKey.id == key_id,
            LLCApiKey.agent_id == agent_id,
            LLCApiKey.revoked_at.is_(None),
        ]
        if company_id is not None:
            conditions.append(LLCApiKey.company_id == str(company_id))
        result = await session.execute(select(LLCApiKey).where(*conditions))
        record = result.scalar_one_or_none()
        if record is None:
            raise KeyError(f"API key {key_id} not found for agent {agent_id}")
        return record

    async def revoke_key(
        self,
        session: AsyncSession,
        agent_id: str,
        key_id: uuid.UUID,
        *,
        company_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
        audited: bool = True,
    ) -> None:
        """Revoke a key (sets revoked_at). Raises KeyError if not found or not owned.

        ``company_id`` is keyword-only and optional so internal callers whose
        scope is already established stay unchanged (#13771); the HTTP route,
        where an untrusted agent/key id pair arrives, always passes it. A
        mismatch raises ``KeyError`` — indistinguishable from "no such key".
        ``audited=False`` skips the activity row so the revoke commits on its own (run keys).
        """
        record = await self._active_key(session, agent_id, key_id, company_id)
        record.revoked_at = datetime.now(timezone.utc)
        if audited:
            await self._audit_revoked(session, record, actor_user_id, actor_agent_id)
        await session.commit()

    async def validate_key(
        self,
        session: AsyncSession,
        raw_key: str,
    ) -> Optional[LLCApiKey]:
        """Return the key record if valid (not revoked, not expired), else None."""
        key_hash = _hash_key(raw_key)
        now = datetime.now(timezone.utc)
        result = await session.execute(
            select(LLCApiKey).where(
                LLCApiKey.key_hash == key_hash,
                LLCApiKey.revoked_at.is_(None),
                or_(LLCApiKey.expires_at.is_(None), LLCApiKey.expires_at > now),
            )
        )
        return result.scalar_one_or_none()


__all__ = ["ApiKeyService"]
