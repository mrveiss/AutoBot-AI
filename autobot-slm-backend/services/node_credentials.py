# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Node Credential Service (#725, #1525, #24526)

One service for the remote-desktop credentials of a node, by kind (``node_credentials.credential_type``):
the reads, writes and deletes are shared, and each kind adds only its own columns and responses.
"""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.egress_allowlist import invalidate_internal_origin_cache
from autobot_shared.logging_manager import get_logger
from config import settings
from models.database import Node, NodeCredential
from models.schemas import (
    RDPCredentialCreate,
    RDPCredentialResponse,
    RDPCredentialUpdate,
    RDPEndpointResponse,
    VNCConnectionInfo,
    VNCCredentialCreate,
    VNCCredentialResponse,
    VNCCredentialUpdate,
    VNCEndpointResponse,
)
from services.encryption import decrypt_data, encrypt_data
from services.vnc_proxy_target import vnc_proxy_path

logger = get_logger(__name__)

RDP_DEFAULT_PORT = 3389

# Connection token cache: {token: (credential_id, expires_at)}
_connection_tokens: Dict[str, Tuple[str, datetime]] = {}


class NodeCredentialService:
    """Manage the node credentials of one kind."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._label = kind.upper()

    @staticmethod
    def _generate_credential_id() -> str:
        """Generate a unique credential ID."""
        return secrets.token_hex(16)

    def _new_columns(self, data: Any) -> Dict[str, Any]:
        """The columns this kind stores for a new credential, secrets already encrypted."""
        raise NotImplementedError

    def _apply_update(self, credential: NodeCredential, data: Any) -> None:
        """Copy the fields this kind can change from *data* onto *credential*."""
        raise NotImplementedError

    def _rows_changed(self) -> None:
        """Called after a committed create, update or delete."""

    async def create_credential(self, db: AsyncSession, node_id: str, data: Any) -> NodeCredential:
        """Create a new credential for a node."""
        result = await db.execute(select(Node).where(Node.node_id == node_id))
        node = result.scalar_one_or_none()
        if not node:
            raise ValueError(f"Node not found: {node_id}")

        credential = NodeCredential(
            credential_id=self._generate_credential_id(),
            node_id=node_id,
            credential_type=self.kind,
            name=data.name,
            is_active=True,
            # Extra settings may hold secrets: stored encrypted for every kind (#24546).
            encrypted_data=encrypt_data(data.extra_data) if data.extra_data else None,
            **self._new_columns(data),
        )

        db.add(credential)
        await db.commit()
        await db.refresh(credential)
        self._rows_changed()

        logger.info("Created %s credential %s for node %s", self._label, credential.credential_id, node_id)
        return credential

    async def get_credential(self, db: AsyncSession, credential_id: str) -> NodeCredential | None:
        """Get a credential of this kind by ID (without decrypting the password)."""
        result = await db.execute(
            select(NodeCredential).where(
                NodeCredential.credential_id == credential_id,
                NodeCredential.credential_type == self.kind,
            )
        )
        return result.scalar_one_or_none()

    async def get_node_credentials(
        self, db: AsyncSession, node_id: str, active_only: bool = True
    ) -> List[NodeCredential]:
        """Get all credentials of this kind for a node."""
        query = select(NodeCredential).where(
            NodeCredential.node_id == node_id,
            NodeCredential.credential_type == self.kind,
        )
        if active_only:
            query = query.where(NodeCredential.is_active == True)  # noqa: E712

        result = await db.execute(query)
        return list(result.scalars().all())

    async def update_credential(self, db: AsyncSession, credential_id: str, data: Any) -> NodeCredential | None:
        """Apply the fields given and stamp the time; None when there is no such credential."""
        credential = await self.get_credential(db, credential_id)
        if not credential:
            return None

        self._apply_update(credential, data)
        if data.extra_data is not None:
            credential.encrypted_data = encrypt_data(data.extra_data)
        credential.updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(credential)
        self._rows_changed()

        logger.info("Updated %s credential %s", self._label, credential_id)
        return credential

    async def delete_credential(self, db: AsyncSession, credential_id: str) -> bool:
        """Delete one credential of this kind; False when there is none."""
        credential = await self.get_credential(db, credential_id)
        if not credential:
            return False

        await db.delete(credential)
        await db.commit()
        self._rows_changed()

        logger.info("Deleted %s credential %s", self._label, credential_id)
        return True

    async def _endpoint_rows(self, db: AsyncSession, active_only: bool) -> List[Tuple[NodeCredential, Node]]:
        """Every credential of this kind with its node, across the fleet."""
        query = (
            select(NodeCredential, Node)
            .join(Node, NodeCredential.node_id == Node.node_id)
            .where(NodeCredential.credential_type == self.kind)
        )

        if active_only:
            query = query.where(NodeCredential.is_active == True)  # noqa: E712

        result = await db.execute(query)
        return result.all()


class RDPCredentialService(NodeCredentialService):
    """RDP credentials of xrdp nodes; the password is optional (#1525)."""

    def __init__(self) -> None:
        super().__init__("rdp")

    def _new_columns(self, data: RDPCredentialCreate) -> Dict[str, Any]:
        return {
            "encrypted_password": encrypt_data(data.password) if data.password else None,
            "port": data.port,
            "vnc_type": data.auth_method,  # the auth method lives in this generic string column
            "websockify_enabled": False,
        }

    def _apply_update(self, credential: NodeCredential, data: RDPCredentialUpdate) -> None:
        if data.name is not None:
            credential.name = data.name
        if data.port is not None:
            credential.port = data.port
        if data.auth_method is not None:
            credential.vnc_type = data.auth_method
        if data.password is not None:
            credential.encrypted_password = encrypt_data(data.password)
        if data.is_active is not None:
            credential.is_active = data.is_active

    async def get_all_rdp_endpoints(self, db: AsyncSession, active_only: bool = True) -> List[RDPEndpointResponse]:
        """Get all RDP endpoints across the fleet."""
        return [
            RDPEndpointResponse(
                credential_id=credential.credential_id,
                node_id=credential.node_id,
                hostname=node.hostname,
                ip_address=node.ip_address,
                name=credential.name,
                port=credential.port or RDP_DEFAULT_PORT,
                auth_method=credential.vnc_type or "pam",
                is_active=credential.is_active,
            )
            for credential, node in await self._endpoint_rows(db, active_only)
        ]

    def to_response(self, credential: NodeCredential) -> RDPCredentialResponse:
        """Convert credential to response schema."""
        return RDPCredentialResponse(
            id=credential.id,
            credential_id=credential.credential_id,
            node_id=credential.node_id,
            name=credential.name,
            port=credential.port or RDP_DEFAULT_PORT,
            auth_method=credential.vnc_type or "pam",
            is_active=credential.is_active,
            last_used=credential.last_used,
            created_at=credential.created_at,
            updated_at=credential.updated_at,
        )


class VNCCredentialService(NodeCredentialService):
    """VNC credentials: display and websockify settings, and one-time connection tokens."""

    def __init__(self) -> None:
        super().__init__("vnc")

    @staticmethod
    def _generate_connection_token() -> str:
        """Generate a short-lived connection token."""
        return secrets.token_urlsafe(32)

    @staticmethod
    def _calculate_vnc_port(display_number: int) -> int:
        """Calculate VNC port from display number (5900 + display)."""
        return 5900 + display_number

    def _rows_changed(self) -> None:
        invalidate_internal_origin_cache()  # the proxy's egress origins come from VNC rows (#22144)

    def _new_columns(self, data: VNCCredentialCreate) -> Dict[str, Any]:
        display_number = data.display_number or settings.vnc_default_display
        return {
            "encrypted_password": encrypt_data(data.password),
            "port": data.port or settings.vnc_default_port,
            "vnc_type": data.vnc_type,
            "display_number": display_number,
            "vnc_port": data.vnc_port or self._calculate_vnc_port(display_number),
            "websockify_enabled": data.websockify_enabled,
        }

    def _apply_update(self, credential: NodeCredential, data: VNCCredentialUpdate) -> None:
        if data.password is not None:
            credential.encrypted_password = encrypt_data(data.password)
        if data.port is not None:
            credential.port = data.port
        if data.display_number is not None:
            credential.display_number = data.display_number
            # Recalculate vnc_port if not explicitly set
            if data.vnc_port is None:
                credential.vnc_port = self._calculate_vnc_port(data.display_number)
        if data.vnc_port is not None:
            credential.vnc_port = data.vnc_port
        if data.websockify_enabled is not None:
            credential.websockify_enabled = data.websockify_enabled
        if data.is_active is not None:
            credential.is_active = data.is_active

    async def get_connection_info(
        self, db: AsyncSession, credential_id: str, generate_token: bool = True
    ) -> VNCConnectionInfo | None:
        """Get connection info with optional temporary token."""
        credential = await self.get_credential(db, credential_id)
        if not credential or not credential.is_active:
            return None

        # Get node for IP address
        result = await db.execute(select(Node).where(Node.node_id == credential.node_id))
        node = result.scalar_one_or_none()
        if not node:
            return None

        connection_token, token_expires_at = self._issue_token(credential_id) if generate_token else (None, None)

        # Update last_used timestamp
        credential.last_used = datetime.now(timezone.utc)
        await db.commit()

        return VNCConnectionInfo(
            credential_id=credential.credential_id,
            node_id=credential.node_id,
            vnc_type=credential.vnc_type or "desktop",
            host=node.ip_address,
            port=credential.port or settings.vnc_default_port,
            display_number=credential.display_number or settings.vnc_default_display,
            # Same-origin path to the SLM's VNC proxy, never the node's own address (#22144)
            websocket_url=vnc_proxy_path(credential.credential_id),
            connection_token=connection_token,
            token_expires_at=token_expires_at,
        )

    def _issue_token(self, credential_id: str) -> Tuple[str, datetime]:
        """A new one-time token for *credential_id*, valid for five minutes."""
        token = self._generate_connection_token()
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        _connection_tokens[token] = (credential_id, expires_at)
        return token, expires_at

    def exchange_token_for_password(self, token: str) -> str | None:
        """Exchange a connection token for the encrypted password (one-time use)."""
        if token not in _connection_tokens:
            return None

        credential_id, expires_at = _connection_tokens.pop(token)

        # Check expiration
        if datetime.now(timezone.utc) > expires_at:
            logger.warning("Connection token expired for credential %s", credential_id)
            return None

        return credential_id

    async def get_password_by_token(self, db: AsyncSession, token: str) -> str | None:
        """Get decrypted password using connection token (one-time use)."""
        credential_id = self.exchange_token_for_password(token)
        if not credential_id:
            return None

        credential = await self.get_credential(db, credential_id)
        if not credential or not credential.encrypted_password:
            return None

        try:
            return decrypt_data(credential.encrypted_password)
        except Exception as e:
            logger.error("Failed to decrypt password for %s: %s", credential_id, type(e).__name__)
            return None

    async def get_all_vnc_endpoints(self, db: AsyncSession, active_only: bool = True) -> List[VNCEndpointResponse]:
        """Get all VNC endpoints across the fleet."""
        return [
            VNCEndpointResponse(
                credential_id=credential.credential_id,
                node_id=credential.node_id,
                hostname=node.hostname,
                ip_address=node.ip_address,
                vnc_type=credential.vnc_type or "desktop",
                name=credential.name,
                port=credential.port or settings.vnc_default_port,
                websocket_url=vnc_proxy_path(credential.credential_id),
                is_active=credential.is_active,
            )
            for credential, node in await self._endpoint_rows(db, active_only)
        ]

    def to_response(self, credential: NodeCredential, node: Node | None = None) -> VNCCredentialResponse:
        """Convert credential to response schema."""
        websocket_url = None
        if node and credential.port:
            websocket_url = vnc_proxy_path(credential.credential_id)

        return VNCCredentialResponse(
            id=credential.id,
            credential_id=credential.credential_id,
            node_id=credential.node_id,
            vnc_type=credential.vnc_type,
            name=credential.name,
            port=credential.port,
            display_number=credential.display_number,
            vnc_port=credential.vnc_port,
            websockify_enabled=credential.websockify_enabled,
            is_active=credential.is_active,
            last_used=credential.last_used,
            created_at=credential.created_at,
            updated_at=credential.updated_at,
            websocket_url=websocket_url,
        )


# Global service instances
rdp_credential_service = RDPCredentialService()
vnc_credential_service = VNCCredentialService()
