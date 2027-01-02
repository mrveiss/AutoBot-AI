# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Secrets Management Service
Handles secure storage, retrieval, and management of secrets with dual-scope support
"""

import json
import sqlite3
from pathlib import Path
from typing import Callable, Dict, List
from uuid import uuid4

from cryptography.fernet import Fernet

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.time_utils import now_utc, parse_utc_iso
from services.secrets_audit_store import (
    ACTION_ACCESSED,
    REASON_EXPIRED,
    REASON_NOT_FOUND,
    AuditLookup,
    ensure_audit_schema,
    fetch_audit_log,
    record_action,
    record_failed_access,
    record_standalone_failed_access,
)
from type_defs.common import Metadata
from utils.secrets_store_migration import (
    ALL_SECRETS_STORE_FILES,
    ensure_and_read_shared_key,
    migrate_legacy_secrets_store,
)

logger = get_logger(__name__)

_INSERT_SECRET_SQL = (  # nosec B105  # parameterized SQL constant for INSERT; all values bound via ? placeholders
    "INSERT INTO secrets ("
    "id, name, description, secret_type, encrypted_value, "
    "scope, chat_id, created_at, updated_at, expires_at, created_by, metadata"
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class SecretsService:
    """Service for managing secrets with encryption and scope isolation"""

    def __init__(self, db_path: str = None, encryption_key: str | None = None) -> None:
        """Initialize the secrets service with encryption"""
        if db_path is None:
            # Canonical data directory (#14081): resolve through ssot_config directly rather than the legacy
            # utils.paths_manager, which reads an unset config.yaml "paths" key and silently falls back to a
            # CWD-relative "data/" -- landing the live secrets DB outside the subtree the filesystem MCP bridge
            # excludes in production.
            data_dir = config.path.data_path
            data_dir.mkdir(parents=True, exist_ok=True)

            # One-time migration off the legacy CWD-relative resolver (#14081 review, #14113): must run before
            # _init_database() creates a fresh, empty database, or an existing deployment's real store is silently
            # orphaned. Migrates the FULL secrets-store file set, not just this class's own db (#14081 review round 5,
            # finding 2): a process that constructs SecretsService alone (a celery worker, with no SecretsManager ever
            # running) must still get the shared key moved here, or _init_encryption below finds no key file and
            # silently mints an unpersisted one nothing else can ever decrypt.
            migrate_legacy_secrets_store(data_dir, ALL_SECRETS_STORE_FILES, "secrets store")

            db_path = str(data_dir / "secrets.db")

        self.db_path = db_path
        self._ensure_db_directory()

        # Initialize encryption
        self._init_encryption(encryption_key)

        # Initialize database
        self._init_database()

    def _ensure_db_directory(self) -> None:
        """Ensure the database directory exists"""
        db_dir = Path(self.db_path).parent
        db_dir.mkdir(parents=True, exist_ok=True)

    def _init_encryption(self, encryption_key: str | None = None) -> None:
        """Initialize encryption with provided or generated key"""
        if encryption_key:
            self.cipher = Fernet(encryption_key.encode())
        else:
            # Check multiple sources for the encryption key
            # 1. Environment variable (direct)
            # 2. Shared canonical key file (#14081 review round 5): minted
            #    and persisted if missing via the helper SecretsManager uses,
            #    cross-process-locked so racing first boots can't each mint
            #    a key. The classes can still DISAGREE on the key: this one
            #    prefers AUTOBOT_SECRETS_KEY (1), api/secrets.py reads only the key file. See #10088.
            #    Replaces the previous fallback, which generated a key on a
            #    WARNING and never wrote it to disk -- undecryptable by any
            #    other process or the next restart.
            env_key = config.secrets_key
            if env_key:
                self.cipher = Fernet(env_key.encode())
                logger.info("Secrets encryption initialized with configured key")
            else:
                self.cipher = Fernet(ensure_and_read_shared_key(Path(self.db_path).parent))

    def _init_database(self) -> None:
        """Initialize the SQLite database with secrets table"""
        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        self._create_secrets_table(cursor)
        self._create_secrets_indexes(cursor)
        ensure_audit_schema(cursor)

        conn.commit()
        conn.close()

    def _create_secrets_table(self, cursor: sqlite3.Cursor) -> None:
        """Create the secrets table if it doesn't exist"""
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS secrets (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                secret_type TEXT NOT NULL,
                encrypted_value TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'general',
                chat_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT,
                created_by TEXT,
                metadata TEXT,
                access_count INTEGER DEFAULT 0,
                last_accessed_at TEXT,
                is_active BOOLEAN DEFAULT 1,
                UNIQUE(name, scope, chat_id)
            )
        """)

    def _create_secrets_indexes(self, cursor: sqlite3.Cursor) -> None:
        """Create indexes for the secrets table"""
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_secrets_scope ON secrets(scope)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_secrets_chat_id ON secrets(chat_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_secrets_name ON secrets(name)")

    def _encrypt_value(self, value: str) -> str:
        """Encrypt a secret value"""
        return self.cipher.encrypt(value.encode()).decode()

    def _decrypt_value(self, encrypted_value: str) -> str:
        """Decrypt a secret value"""
        return self.cipher.decrypt(encrypted_value.encode()).decode()

    def _row_to_secret_dict(self, row: tuple, include_encrypted: bool = False) -> Dict:
        """Convert a database row to a secret dictionary"""
        secret = {
            "id": row[0],
            "name": row[1],
            "description": row[2],
            "secret_type": row[3],
            "scope": row[5],
            "chat_id": row[6],
            "created_at": row[7],
            "updated_at": row[8],
            "expires_at": row[9],
            "metadata": json.loads(row[10]) if row[10] else {},
            "access_count": row[11],
            # #16579: _require_owner treats a missing created_by as a denial (#13628's fail-closed rule), and this
            # mapper never carried the key -- so load(), rotate() and revoke() refused the credential's real owner.
            # The list path (_row_to_secret_list_item) always mapped it, which is why the column existed unnoticed.
            "created_by": row[12],
        }
        if include_encrypted:
            secret["_encrypted_value"] = row[4]
        return secret

    def _row_to_secret_list_item(self, row: tuple) -> Dict:
        """Convert a database row to a secret list item (without encrypted value).

        Row order must match _build_list_secrets_query SELECT columns.
        """
        return {
            "id": row[0],
            "name": row[1],
            "description": row[2],
            "secret_type": row[3],
            "scope": row[4],
            "chat_id": row[5],
            "created_at": row[6],
            "updated_at": row[7],
            "expires_at": row[8],
            "access_count": row[9],
            "created_by": row[10],
        }

    def _is_secret_expired(self, expires_at: str | None) -> bool:
        """Check if a secret has expired"""
        if not expires_at:
            return False
        return parse_utc_iso(expires_at) < now_utc()

    def _update_access_tracking(self, cursor: sqlite3.Cursor, secret_id: str, accessed_by: str | None) -> None:
        """Update access count and audit log for a secret"""
        cursor.execute(
            """
            UPDATE secrets
            SET access_count = access_count + 1,
                last_accessed_at = ?
            WHERE id = ?
        """,
            (now_utc().isoformat(), secret_id),
        )
        self._audit_action(cursor, secret_id, ACTION_ACCESSED, accessed_by)

    def _build_secret_result(
        self,
        secret_id: str,
        name: str,
        description: str | None,
        secret_type: str,
        scope: str,
        chat_id: str | None,
        now: str,
        expires_at: str | None,
    ) -> dict:
        """Build secret result dict. Helper for create_secret. Ref: #1088."""
        return {
            "id": secret_id,
            "name": name,
            "description": description,
            "secret_type": secret_type,
            "scope": scope,
            "chat_id": chat_id,
            "created_at": now,
            "expires_at": expires_at,
        }

    def create_secret(
        self,
        name: str,
        secret_type: str,
        value: str,
        scope: str = "general",
        chat_id: str | None = None,
        description: str | None = None,
        expires_at: str | None = None,
        metadata: Dict | None = None,
        created_by: str | None = None,
        secret_id: str | None = None,
        claim: Callable[[sqlite3.Cursor, str], Dict | None] | None = None,
    ) -> Metadata:
        """Create a new secret with encryption.

        *claim* runs in the same write transaction, before the insert, with the encrypted value: it raises to refuse
        the name, or returns the metadata of a row it wrote itself, and then nothing is inserted.
        """
        secret_id = secret_id or str(uuid4())
        encrypted_value = self._encrypt_value(value)
        now = now_utc().isoformat()

        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        try:
            if claim is not None:
                cursor.execute("BEGIN IMMEDIATE")  # the write lock first, so what it reads stays true
                if (claimed := claim(cursor, encrypted_value)) is not None:
                    conn.commit()
                    return claimed
            cursor.execute(
                _INSERT_SECRET_SQL,
                (
                    secret_id,
                    name,
                    description,
                    secret_type,
                    encrypted_value,
                    scope,
                    chat_id,
                    now,
                    now,
                    expires_at,
                    created_by,
                    json.dumps(metadata) if metadata else None,
                ),
            )

            self._audit_action(cursor, secret_id, "created", created_by)
            conn.commit()
            return self._build_secret_result(secret_id, name, description, secret_type, scope, chat_id, now, expires_at)
        except sqlite3.IntegrityError:
            conn.rollback()
            raise ValueError(f"A secret with this name already exists in scope '{scope}' for chat '{chat_id}'")
        finally:
            conn.close()

    def _build_get_secret_query(
        self,
        secret_id: str | None,
        name: str | None,
        scope: str,
        chat_id: str | None,
    ) -> tuple[str | None, List]:
        """Build query and params for get_secret. Returns (query, params) or (None, [])."""
        # #16579: created_by is APPENDED, not inserted beside the related columns: _row_to_secret_dict reads this
        # tuple positionally, so a mid-list insert would silently shift nine mappings. Appending leaves them alone.
        base_query = """
            SELECT id, name, description, secret_type, encrypted_value,
                   scope, chat_id, created_at, updated_at, expires_at,
                   metadata, access_count, created_by
            FROM secrets
            WHERE is_active = 1
        """
        params: List = []

        if secret_id:
            return base_query + " AND id = ?", [secret_id]
        elif name:
            query = base_query + " AND name = ? AND scope = ?"
            params = [name, scope]
            if scope == "chat" and chat_id:
                query += " AND chat_id = ?"
                params.append(chat_id)
            return query, params
        return None, []

    def get_secret(
        self,
        secret_id: str | None = None,
        name: str | None = None,
        scope: str = "general",
        chat_id: str | None = None,
        include_value: bool = False,
        accessed_by: str | None = None,
    ) -> Metadata | None:
        """Get a secret by ID or name with optional value decryption"""
        query, params = self._build_get_secret_query(secret_id, name, scope, chat_id)
        if query is None:
            return None

        lookup = AuditLookup(name=name, secret_id=secret_id, scope=scope, chat_id=chat_id, performed_by=accessed_by)

        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        try:
            cursor.execute(query, params)
            row = cursor.fetchone()

            if not row:
                record_failed_access(cursor, lookup, REASON_NOT_FOUND)
                return None

            secret = self._row_to_secret_dict(row, include_encrypted=True)

            # Check expiration
            if self._is_secret_expired(secret["expires_at"]):
                record_failed_access(cursor, lookup, REASON_EXPIRED, secret["id"])
                return None

            # Handle value decryption and access tracking
            if include_value:
                secret["value"] = self._decrypt_value(secret.pop("_encrypted_value"))
                self._update_access_tracking(cursor, secret["id"], accessed_by)
                conn.commit()
            else:
                secret.pop("_encrypted_value", None)

            return secret
        finally:
            conn.close()

    def record_access_failure(
        self,
        reason: str,
        name: str | None = None,
        scope: str = "general",
        chat_id: str | None = None,
        accessed_by: str | None = None,
        secret_id: str | None = None,
    ) -> None:
        """Record a failed access that the *caller* rejected, not the lookup.

        A row can be found, unexpired, and still unusable -- the wrong
        ``secret_type``, a value that will not parse, or a lookup that raised.
        Those verdicts are reached after ``get_secret()`` has returned, so only
        the caller can report them (#15023 AC3).
        """
        record_standalone_failed_access(
            self.db_path,
            AuditLookup(name=name, scope=scope, chat_id=chat_id, performed_by=accessed_by),
            reason,
            secret_id,
        )

    def _build_list_secrets_query(
        self,
        scope: str | None,
        chat_id: str | None,
        secret_type: str | None,
        include_expired: bool,
    ) -> tuple[str, List]:
        """Build query and params for list_secrets."""
        query = """
            SELECT id, name, description, secret_type, scope, chat_id,
                   created_at, updated_at, expires_at, access_count, created_by
            FROM secrets
            WHERE is_active = 1
        """
        params: List = []

        if scope:
            query += " AND scope = ?"
            params.append(scope)
        if chat_id:
            query += " AND chat_id = ?"
            params.append(chat_id)
        if secret_type:
            query += " AND secret_type = ?"
            params.append(secret_type)
        if not include_expired:
            query += " AND (expires_at IS NULL OR datetime(expires_at) > datetime('now'))"

        return query + " ORDER BY created_at DESC", params

    def list_secrets(
        self,
        scope: str | None = None,
        chat_id: str | None = None,
        secret_type: str | None = None,
        include_expired: bool = False,
    ) -> List[Metadata]:
        """List secrets based on filters"""
        query, params = self._build_list_secrets_query(scope, chat_id, secret_type, include_expired)

        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        try:
            cursor.execute(query, params)
            return [self._row_to_secret_list_item(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def _build_update_params(
        self,
        name: str | None,
        description: str | None,
        value: str | None,
        expires_at: str | None,
        metadata: Dict | None,
    ) -> tuple[List[str], List]:
        """Build update clauses and params for update_secret."""
        updates: List[str] = []
        params: List = []

        if name is not None:
            updates.append("name = ?")
            params.append(name)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if value is not None:
            updates.append("encrypted_value = ?")
            params.append(self._encrypt_value(value))
        if expires_at is not None:
            updates.append("expires_at = ?")
            params.append(expires_at)
        if metadata is not None:
            updates.append("metadata = ?")
            params.append(json.dumps(metadata))

        return updates, params

    def update_secret(
        self,
        secret_id: str,
        name: str | None = None,
        description: str | None = None,
        value: str | None = None,
        expires_at: str | None = None,
        metadata: Dict | None = None,
        updated_by: str | None = None,
        owned_by: str | None = None,
    ) -> bool:
        """Update an existing secret; with *owned_by*, only while that person is its recorded owner"""
        updates, params = self._build_update_params(name, description, value, expires_at, metadata)
        if not updates:
            return False

        updates.append("updated_at = ?")
        params += [now_utc().isoformat(), secret_id]
        query = f"UPDATE secrets SET {', '.join(updates)} WHERE id = ? AND is_active = 1"  # nosec B608  # column names
        if owned_by is not None:
            query += " AND created_by = ?"
            params.append(owned_by)
        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        try:
            cursor.execute(query, params)
            if cursor.rowcount > 0:
                self._audit_action(cursor, secret_id, "updated", updated_by)
                conn.commit()
                return True
            return False
        finally:
            conn.close()

    def delete_secret(
        self,
        secret_id: str,
        hard_delete: bool = False,
        deleted_by: str | None = None,
        owned_by: str | None = None,
    ) -> bool:
        """Delete or deactivate a secret; with *owned_by*, only while that person is its recorded owner"""
        if hard_delete:
            action, query, params = "deleted", "DELETE FROM secrets WHERE id = ?", [secret_id]
        else:
            action, params = "deactivated", [now_utc().isoformat(), secret_id]
            query = "UPDATE secrets SET is_active = 0, updated_at = ? WHERE id = ? AND is_active = 1"
        if owned_by is not None:
            query += " AND created_by = ?"
            params.append(owned_by)
        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()
        try:
            cursor.execute(query, params)
            if cursor.rowcount == 0:
                return False
            self._audit_action(cursor, secret_id, action, deleted_by)
            conn.commit()
            return True
        finally:
            conn.close()

    def transfer_secret(
        self,
        secret_id: str,
        from_scope: str,
        to_scope: str,
        target_chat_id: str | None = None,
        transferred_by: str | None = None,
    ) -> bool:
        """Transfer a secret between scopes"""
        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        # Verify secret exists and matches from_scope
        cursor.execute("SELECT scope FROM secrets WHERE id = ? AND is_active = 1", (secret_id,)),
        row = cursor.fetchone()

        if not row or row[0] != from_scope:
            conn.close()
            return False

        # Update scope and chat_id
        cursor.execute(
            "UPDATE secrets SET scope = ?, chat_id = ?, updated_at = ? WHERE id = ?",
            (
                to_scope,
                target_chat_id,
                now_utc().isoformat(),
                secret_id,
            ),
        )

        if cursor.rowcount > 0:
            details = {
                "from_scope": from_scope,
                "to_scope": to_scope,
                "target_chat_id": target_chat_id,
            }
            self._audit_action(cursor, secret_id, "transferred", transferred_by, details)
            conn.commit()
            conn.close()
            return True

        conn.close()
        return False

    def cleanup_chat_secrets(
        self,
        chat_id: str,
        action: str = "delete",  # "delete", "transfer", "export"
        target_chat_id: str | None = None,
        cleaned_by: str | None = None,
    ) -> Metadata:
        """Clean up secrets when a chat is deleted"""
        conn = sqlite3.connect(self.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
        cursor = conn.cursor()

        # Get all secrets for the chat
        cursor.execute(
            "SELECT id, name FROM secrets WHERE chat_id = ? AND is_active = 1",
            (chat_id,),
        ),
        chat_secrets = cursor.fetchall()

        results = {
            "action": action,
            "chat_id": chat_id,
            "affected_secrets": len(chat_secrets),
            "secrets": [],
        }

        for secret_id, name in chat_secrets:
            if action == "delete":
                self.delete_secret(secret_id, deleted_by=cleaned_by)
                results["secrets"].append({"id": secret_id, "name": name, "status": "deleted"})

            elif action == "transfer" and target_chat_id:
                success = self.transfer_secret(secret_id, "chat", "chat", target_chat_id, cleaned_by)
                results["secrets"].append(
                    {
                        "id": secret_id,
                        "name": name,
                        "status": "transferred" if success else "failed",
                    }
                )

            elif action == "export":
                # Export logic would go here
                results["secrets"].append({"id": secret_id, "name": name, "status": "exported"})

        conn.close()
        return results

    def _audit_action(
        self,
        cursor: sqlite3.Cursor,
        secret_id: str,
        action: str,
        performed_by: str | None = None,
        details: Dict | None = None,
    ) -> None:
        """Add an audit log entry"""
        record_action(cursor, secret_id, action, performed_by, details)

    def get_audit_log(self, secret_id: str | None = None, limit: int = 100) -> List[Metadata]:
        """Get audit log entries"""
        return fetch_audit_log(self.db_path, secret_id, limit)


# Singleton instance getter (thread-safe)
import threading

_secrets_service = None
_secrets_service_lock = threading.Lock()


def get_secrets_service() -> SecretsService:
    """Get or create the secrets service singleton (thread-safe)."""
    global _secrets_service
    if _secrets_service is None:
        with _secrets_service_lock:
            # Double-check after acquiring lock
            if _secrets_service is None:
                _secrets_service = SecretsService()
    return _secrets_service


def reset_secrets_service() -> None:
    """Reset the secrets service singleton (forces reload with fresh config).

    Use this when encryption key configuration changes and the service needs
    to reinitialize with the new key.
    """
    global _secrets_service
    with _secrets_service_lock:
        _secrets_service = None
        logger.info("SecretsService singleton reset - will reinitialize on next access")
