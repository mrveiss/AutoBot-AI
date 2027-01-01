# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Integration tests for SSO encrypted credential storage (MVA-3883, GH#9685, #22630).

#22630: provider secrets are sealed in the SLM's own vault (the real ``services/slm_vault.py`` and its
envelope over in-memory rows, ``tests/test_slm_vault_double.py``) and checked by KEY NAME; the legacy
``SystemSecret`` row is a read fallback only until a provider is saved again.

Tests SSOSecretsManager for:
- Creating and encrypting SSO provider secrets
- Updating and deleting provider secrets
- Migrating plaintext to encrypted storage
- Handling decryption failures gracefully

The slm-backend root conftest stubs ``sqlalchemy`` / ``models.database`` / ``services.encryption`` as MagicMocks
(#11798), so this module swaps in the REAL ones at import time (the pattern of tests/services/code_version_test.py),
then restores the stubs. The swap is re-activated per test by ``async_session`` (``_real_modules_swapped()``),
because SSOSecretsManager resolves those modules through sys.modules at call time.
"""

import contextlib
import importlib
import importlib.util
import os
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_SLM_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(_SLM_ROOT / "tests"))
import test_slm_vault_double as _slm_double  # noqa: E402

for _p in (str(_SLM_ROOT), str(_SLM_ROOT.parent)):  # slm root + repo root (autobot_shared)
    if _p not in sys.path:
        sys.path.insert(0, _p)

# The real EncryptionService requires a master key at first use; provide a
# deterministic test-only default without clobbering a real environment.
os.environ.setdefault("SLM_ENCRYPTION_KEY", "unit-test-encryption-key-0123456789abcdef")

_SWAP_PREFIXES = ("sqlalchemy", "aiosqlite")
_SWAP_KEYS = (
    "models.database",
    "services.encryption",
    "user_management.services.vault_client",
    "user_management.services.sso_secrets",
)


def _is_swap_key(name: str) -> bool:
    return name in _SWAP_KEYS or any(name == p or name.startswith(p + ".") for p in _SWAP_PREFIXES)


def _load_real_module(name: str, path: Path):
    """Exec *path* under canonical *name* (registered so runtime imports resolve)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    with _slm_double.import_seams():  # the consumers' ``from services import slm_vault`` style imports resolve
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


# Snapshot and clear EVERY swapped key (not just the ones the root conftest
# stubs): earlier-collected files leave extra child stubs such as
# ``sqlalchemy.exc`` in sys.modules, and one cached MagicMock child poisons
# the real package import (see code_version_test.py, #11737).
_orig_modules = {name: mod for name, mod in sys.modules.items() if _is_swap_key(name)}
for _name in list(_orig_modules):
    del sys.modules[_name]
try:
    for _name in (
        "sqlalchemy",
        "sqlalchemy.ext.asyncio",
        "sqlalchemy.orm",
        # The aiosqlite dialect is resolved lazily at create_async_engine()
        # time; import it now while the real package tree is intact.
        "sqlalchemy.dialects.sqlite.aiosqlite",
    ):
        importlib.import_module(_name)

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    _real_md = _load_real_module("models.database", _SLM_ROOT / "models" / "database.py")
    _real_enc = _load_real_module("services.encryption", _SLM_ROOT / "services" / "encryption.py")
    _real_vc = _load_real_module(
        "user_management.services.vault_client",
        _SLM_ROOT / "user_management" / "services" / "vault_client.py",
    )
    # Force the legacy SystemSecret code path deterministically: an env with
    # AUTOBOT_INTERNAL_API_KEY / SLM_SERVICE_KEY set would flip is_configured()
    # and route store/retrieve to live HTTP vault calls.  This mutates only our
    # private real-loaded instance, never the conftest stub other files see.
    _real_vc._SERVICE_KEY = ""
    _real_sso = _load_real_module(
        "user_management.services.sso_secrets",
        _SLM_ROOT / "user_management" / "services" / "sso_secrets.py",
    )

    Base = _real_md.Base
    SystemSecret = _real_md.SystemSecret
    decrypt_data = _real_enc.decrypt_data
    SSOSecretsManager = _real_sso.SSOSecretsManager

    _REAL_MODULES = {name: mod for name, mod in sys.modules.items() if _is_swap_key(name)}
finally:
    for _name in [name for name in sys.modules if _is_swap_key(name)]:
        del sys.modules[_name]
    for _name, _mod in _orig_modules.items():
        sys.modules[_name] = _mod


@contextlib.contextmanager
def _real_modules_swapped():
    """Temporarily put the real sqlalchemy/product modules back into sys.modules."""
    saved = {name: sys.modules.get(name) for name in _REAL_MODULES}
    sys.modules.update(_REAL_MODULES)
    try:
        yield
    finally:
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def slm(monkeypatch):
    """The SLM vault over in-memory rows; installed while the real modules are swapped in."""
    monkeypatch.delenv("AUTOBOT_INTERNAL_API_KEY", raising=False)
    with _real_modules_swapped():
        yield _slm_double.install(monkeypatch)


# Test fixtures setup
@pytest.fixture
async def async_session():
    """Create an async test database session (real modules swapped in)."""
    with _real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)  # canonical: ignore py-adhoc-db-engine

        # Create tables
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Create session factory
        async_session_maker = sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
            engine, class_=AsyncSession, expire_on_commit=False
        )

        async with async_session_maker() as session:
            yield session

        await engine.dispose()


@pytest.fixture
def provider_id():
    """Generate a test provider UUID."""
    return uuid.uuid4()


@pytest.fixture
def oauth_config():
    """Sample OAuth provider config with plaintext secrets."""
    return {
        "client_id": "test_client_123",
        "client_secret": "secret_abc_oauth",
        "authorize_url": "https://provider.com/oauth/authorize",
        "token_url": "https://provider.com/oauth/token",
        "userinfo_url": "https://provider.com/oauth/userinfo",
        "scope": "openid email profile",
    }


@pytest.fixture
def ldap_config():
    """Sample LDAP provider config with plaintext bind password."""
    return {
        "server_url": "ldap://ldap.example.com:389",
        "bind_dn": "cn=admin,dc=example,dc=com",
        "bind_password": "ldap_secret_password_123",
        "base_dn": "dc=example,dc=com",
        "user_filter": "(uid={username})",
    }


class TestSSOSecretsManagerIntegration:
    """Integration tests for SSOSecretsManager with real async database."""

    @pytest.mark.asyncio
    async def test_store_secrets_creates_encrypted_secrets(self, async_session, provider_id, oauth_config, slm):
        """Test that store_secrets extracts and encrypts sensitive fields."""
        manager = SSOSecretsManager(async_session)

        # Store secrets
        sanitized = await manager.store_secrets(provider_id, oauth_config)
        await async_session.commit()

        # Verify sanitized config has reference, not plaintext
        assert "client_secret" not in sanitized
        assert "client_secret_ref" in sanitized
        assert sanitized["client_secret_ref"] == f"sso:provider:{provider_id}:client_secret"

        # Verify other fields preserved
        assert sanitized["client_id"] == "test_client_123"
        assert sanitized["authorize_url"] == "https://provider.com/oauth/authorize"

        # The secret is in the SLM vault under its key name, sealed, and nowhere in the legacy table.
        name = f"sso:provider:{provider_id}:client_secret"
        assert slm.names() == [name]
        assert slm.rows[name].category == "sso"
        assert "secret_abc_oauth" not in repr(slm.rows[name].sealed_value) + repr(slm.rows[name].wrapped_dek)
        legacy = await async_session.execute(select(SystemSecret).where(SystemSecret.key == name))
        assert legacy.scalar_one_or_none() is None

        # Verify decryption works
        assert await manager.retrieve_secret(provider_id, "client_secret") == "secret_abc_oauth"

    @pytest.mark.asyncio
    async def test_store_secrets_handles_multiple_sensitive_fields(self, async_session, provider_id, ldap_config, slm):
        """Test storing config with bind_password field."""
        manager = SSOSecretsManager(async_session)

        # Store LDAP config with bind_password
        sanitized = await manager.store_secrets(provider_id, ldap_config)
        await async_session.commit()

        # Verify bind_password was extracted
        assert "bind_password" not in sanitized
        assert "bind_password_ref" in sanitized
        assert sanitized["bind_dn"] == "cn=admin,dc=example,dc=com"

        # Verify secret stored in the SLM vault
        assert slm.names() == [f"sso:provider:{provider_id}:bind_password"]
        assert await manager.retrieve_secret(provider_id, "bind_password") == "ldap_secret_password_123"

    @pytest.mark.asyncio
    async def test_store_secrets_updates_existing_secret(self, async_session, provider_id, oauth_config, slm):
        """Test that updating provider updates the encrypted secret."""
        manager = SSOSecretsManager(async_session)

        # Store initial secret
        await manager.store_secrets(provider_id, oauth_config)
        await async_session.commit()

        # Update with new secret
        new_config = oauth_config.copy()
        new_config["client_secret"] = "new_secret_xyz"

        await manager.store_secrets(provider_id, new_config)
        await async_session.commit()

        # A rotation: one entry, the new value resolved on the next read, two audited operations
        assert slm.names() == [f"sso:provider:{provider_id}:client_secret"]
        assert await manager.retrieve_secret(provider_id, "client_secret") == "new_secret_xyz"
        assert [e["operation"] for e in slm.audit] == ["set", "rotate"]
        assert "secret_abc_oauth" not in repr(slm.audit) and "new_secret_xyz" not in repr(slm.audit)

    @pytest.mark.asyncio
    async def test_retrieve_secret_decrypts_successfully(self, async_session, provider_id, oauth_config):
        """Test retrieving and decrypting a stored secret."""
        manager = SSOSecretsManager(async_session)

        # Store secret first
        await manager.store_secrets(provider_id, oauth_config)
        await async_session.commit()

        # Retrieve and verify
        decrypted = await manager.retrieve_secret(provider_id, "client_secret")
        assert decrypted == "secret_abc_oauth"

    @pytest.mark.asyncio
    async def test_retrieve_secret_returns_none_for_missing(self, async_session, provider_id):
        """Test that retrieve_secret returns None for non-existent secret."""
        manager = SSOSecretsManager(async_session)

        # Try to retrieve non-existent secret
        result = await manager.retrieve_secret(provider_id, "client_secret")
        assert result is None

    @pytest.mark.asyncio
    async def test_retrieve_secret_handles_decryption_failure(self, async_session, provider_id):
        """Test graceful handling of decryption failures."""
        manager = SSOSecretsManager(async_session)

        # Store a secret with corrupted encryption
        secret = SystemSecret(
            key=f"sso:provider:{provider_id}:client_secret",
            encrypted_value="corrupted_data_that_cant_decrypt",
            category="sso",
            description=f"SSO client_secret for provider {provider_id}",
        )
        async_session.add(secret)
        await async_session.commit()

        # Attempt to retrieve should raise ValueError with clear message
        with pytest.raises(ValueError, match="Failed to decrypt secret client_secret"):
            await manager.retrieve_secret(provider_id, "client_secret")

    @pytest.mark.asyncio
    async def test_delete_secrets_removes_all_provider_secrets(self, async_session, provider_id, oauth_config, slm):
        """Test that delete_secrets removes all associated secrets."""
        manager = SSOSecretsManager(async_session)

        await manager.store_secrets(provider_id, oauth_config)
        await async_session.commit()
        assert slm.names() == [f"sso:provider:{provider_id}:client_secret"]

        await manager.delete_secrets(provider_id)
        await async_session.commit()
        assert slm.names() == []  # with its audit entry
        assert [e["operation"] for e in slm.audit] == ["set", "delete"]

    @pytest.mark.asyncio
    async def test_delete_secrets_with_an_unusable_root_key_still_removes_the_entry(
        self, async_session, provider_id, oauth_config, slm, monkeypatch
    ):
        """#22630: a delete needs no key; skipping it would leave the entry to resurrect once the key returns."""
        manager = SSOSecretsManager(async_session)
        await manager.store_secrets(provider_id, oauth_config)
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

        await manager.delete_secrets(provider_id)

        assert slm.names() == []
        assert [e["operation"] for e in slm.audit] == ["set", "delete"]

    @pytest.mark.asyncio
    async def test_has_plaintext_secrets_detects_plaintext(self, oauth_config):
        """Test detection of plaintext secrets in config."""
        manager = SSOSecretsManager(AsyncMock())

        # Config with plaintext secret
        assert await manager.has_plaintext_secrets(oauth_config) is True

        # Config without sensitive fields
        safe_config = {"client_id": "test_123", "authorize_url": "https://example.com"}
        assert await manager.has_plaintext_secrets(safe_config) is False

    @pytest.mark.asyncio
    async def test_migrate_plaintext_to_secrets_converts_successfully(self, async_session, provider_id, oauth_config):
        """Test migration from plaintext to encrypted storage."""
        manager = SSOSecretsManager(async_session)

        # Migrate plaintext config
        sanitized = await manager.migrate_plaintext_to_secrets(provider_id, oauth_config)
        await async_session.commit()

        # Verify migration created encrypted secrets
        assert "client_secret" not in sanitized
        assert "client_secret_ref" in sanitized

        # Verify secret can be retrieved
        decrypted = await manager.retrieve_secret(provider_id, "client_secret")
        assert decrypted == "secret_abc_oauth"

    @pytest.mark.asyncio
    async def test_migrate_plaintext_skips_already_migrated(self, async_session, provider_id):
        """Test that migration skips configs without plaintext secrets."""
        manager = SSOSecretsManager(async_session)

        # Config already migrated (has references)
        migrated_config = {
            "client_id": "test_123",
            "client_secret_ref": f"sso:provider:{provider_id}:client_secret",
        }

        # Should return unchanged
        result = await manager.migrate_plaintext_to_secrets(provider_id, migrated_config)
        assert result == migrated_config

    @pytest.mark.asyncio
    async def test_store_secrets_handles_empty_secret_values(self, async_session, provider_id, slm):
        """Test that empty/null secret values are not stored."""
        manager = SSOSecretsManager(async_session)

        # Config with empty client_secret
        config = {
            "client_id": "test_123",
            "client_secret": "",
            "authorize_url": "https://example.com",
        }

        sanitized = await manager.store_secrets(provider_id, config)
        await async_session.commit()

        # Empty values should not create secrets
        assert slm.names() == []

        # Sanitized config should not have reference either
        assert "client_secret_ref" not in sanitized


class TestSSOSecretsManagerLegacyReadFallback:
    """A secret an earlier version left in ``SystemSecret`` is read until the provider is saved again (#22630)."""

    @pytest.mark.asyncio
    async def test_a_legacy_row_is_read_when_the_vault_has_none(self, async_session, provider_id, slm):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("legacy-secret"), category="sso"))
        await async_session.commit()

        manager = SSOSecretsManager(async_session)
        assert await manager.retrieve_secret(provider_id, "client_secret") == "legacy-secret"
        assert slm.names() == [], "reading a legacy row must not copy it into the vault"

    @pytest.mark.asyncio
    async def test_deleting_a_legacy_only_secret_is_audited_with_its_store(self, async_session, provider_id, slm):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("legacy-secret"), category="sso"))
        await async_session.commit()

        await SSOSecretsManager(async_session).delete_secrets(provider_id, actor="admin-2")
        await async_session.commit()

        assert (await async_session.execute(select(SystemSecret).where(SystemSecret.key == key))).first() is None
        assert [(e["resource"], e["actor"], e["operation"], e.get("store")) for e in slm.audit] == [
            (key, "admin-2", "delete", "legacy")
        ]
        assert slm.attempt_sessions == [async_session] and "legacy-secret" not in repr(slm.audit)

    @pytest.mark.asyncio
    async def test_a_vault_entry_and_a_legacy_row_are_one_audited_delete(
        self, async_session, provider_id, oauth_config, slm
    ):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("stale-legacy"), category="sso"))
        manager = SSOSecretsManager(async_session)
        await manager.store_secrets(provider_id, oauth_config, actor="admin-1")

        await manager.delete_secrets(provider_id, actor="admin-2")

        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin-1", "set"), ("admin-2", "delete")]

    @pytest.mark.asyncio
    async def test_the_vault_wins_over_a_legacy_row_and_a_save_never_writes_the_legacy_table(
        self, async_session, provider_id, oauth_config, slm
    ):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("stale-legacy"), category="sso"))
        await async_session.commit()

        manager = SSOSecretsManager(async_session)
        await manager.store_secrets(provider_id, oauth_config)

        assert await manager.retrieve_secret(provider_id, "client_secret") == "secret_abc_oauth"
        legacy = (await async_session.execute(select(SystemSecret).where(SystemSecret.key == key))).scalar_one()
        assert decrypt_data(legacy.encrypted_value) == "stale-legacy", "the legacy row is neither rewritten nor deleted"


class TestSSOSecretsManagerUnreadableVault:
    """A vault entry the root key cannot open is the CURRENT value; a superseded legacy copy is never served."""

    @pytest.mark.asyncio
    async def test_an_unreadable_vault_entry_refuses_and_never_serves_the_legacy_row(
        self, async_session, provider_id, oauth_config, slm, monkeypatch
    ):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("stale-legacy"), category="sso"))
        manager = SSOSecretsManager(async_session)
        await manager.store_secrets(provider_id, oauth_config)
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

        with pytest.raises(slm.module.SlmVaultUnavailable) as refused:
            await manager.retrieve_secret(provider_id, "client_secret")

        assert "stale-legacy" not in str(refused.value)
        assert slm.module.refusal_http(refused.value).status_code == 503

    @pytest.mark.asyncio
    async def test_an_unmigrated_field_still_falls_back_when_the_root_key_is_unusable(
        self, async_session, provider_id, slm, monkeypatch
    ):
        from services.encryption import encrypt_data

        key = f"sso:provider:{provider_id}:client_secret"
        async_session.add(SystemSecret(key=key, encrypted_value=encrypt_data("legacy-secret"), category="sso"))
        await async_session.commit()
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

        assert await SSOSecretsManager(async_session).retrieve_secret(provider_id, "client_secret") == "legacy-secret"


class TestSSOSecretsManagerEdgeCases:
    """Edge case tests for SSOSecretsManager."""

    @pytest.mark.asyncio
    async def test_concurrent_updates_to_same_secret(self, async_session, provider_id, oauth_config):
        """Test that concurrent updates don't corrupt secrets."""
        manager = SSOSecretsManager(async_session)

        # Store initial secret
        await manager.store_secrets(provider_id, oauth_config)
        await async_session.commit()

        # Simulate concurrent updates (in practice would be different sessions)
        config1 = oauth_config.copy()
        config1["client_secret"] = "concurrent_secret_1"

        config2 = oauth_config.copy()
        config2["client_secret"] = "concurrent_secret_2"

        await manager.store_secrets(provider_id, config1)
        await async_session.commit()

        await manager.store_secrets(provider_id, config2)
        await async_session.commit()

        # Last write should win
        decrypted = await manager.retrieve_secret(provider_id, "client_secret")
        assert decrypted == "concurrent_secret_2"

    @pytest.mark.asyncio
    async def test_unicode_secrets_handled_correctly(self, async_session, provider_id):
        """Test that Unicode characters in secrets are preserved."""
        manager = SSOSecretsManager(async_session)

        # Config with Unicode secret
        config = {
            "client_id": "test_123",
            "client_secret": "密碼secret🔐test",
            "authorize_url": "https://example.com",
        }

        await manager.store_secrets(provider_id, config)
        await async_session.commit()

        # Verify Unicode preserved after encryption/decryption
        decrypted = await manager.retrieve_secret(provider_id, "client_secret")
        assert decrypted == "密碼secret🔐test"

    @pytest.mark.asyncio
    async def test_very_long_secret_values(self, async_session, provider_id):
        """Test handling of very long secret values (e.g., long API keys)."""
        manager = SSOSecretsManager(async_session)

        # Generate a 2KB secret
        long_secret = "x" * 2048
        config = {
            "client_id": "test_123",
            "client_secret": long_secret,
            "authorize_url": "https://example.com",
        }

        await manager.store_secrets(provider_id, config)
        await async_session.commit()

        # Verify long secret preserved
        decrypted = await manager.retrieve_secret(provider_id, "client_secret")
        assert decrypted == long_secret
        assert len(decrypted) == 2048


@pytest.mark.asyncio
async def test_a_non_string_field_writes_no_field(async_session, provider_id, slm):
    both = {"client_secret": "g-1", "bind_password": [1]}  # pragma: allowlist secret
    with pytest.raises(ValueError):
        await SSOSecretsManager(async_session).store_secrets(provider_id, both)
    assert slm.names() == [] and slm.audit == []


@pytest.mark.asyncio
async def test_a_failed_listing_refuses_a_delete(async_session, provider_id, slm, monkeypatch):
    manager = SSOSecretsManager(async_session)
    await manager.store_secrets(provider_id, {"client_secret": "g-1"}, actor="a-9")
    monkeypatch.setattr(_real_vc, "is_configured", lambda: True)
    monkeypatch.setattr(_real_vc, "vault_list", AsyncMock(side_effect=_real_vc.VaultClientError("500")))
    with pytest.raises(_real_vc.VaultClientError):
        await manager.delete_secrets(provider_id)
    assert slm.names() == [f"sso:provider:{provider_id}:client_secret"] and slm.audit[0]["actor"] == "a-9"


@pytest.mark.asyncio
async def test_a_save_after_a_stage_voids_the_stage(async_session, provider_id, oauth_config, slm):
    """A later credential save (value B) must not be replaced by an earlier rotation's staged value (#23223)."""
    name = f"sso:provider:{provider_id}:client_secret"
    await slm.module.set_pending(None, name, "staged-A", secret_type="sso-credential")  # pragma: allowlist secret
    await SSOSecretsManager(async_session).store_secrets(provider_id, oauth_config, actor="admin-1")
    with pytest.raises(slm.module.SlmVaultStagedSuperseded):
        await slm.module.promote_pending(None, name, staged=slm.module.staged_token("staged-A"))
    assert await slm.module.get_secret(None, name) == oauth_config["client_secret"]
