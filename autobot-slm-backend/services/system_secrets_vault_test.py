# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Integration tests for the system_secrets -> secrets-vault bridge (#10088 Task 6a, #22630).

#22630: the canonical store is the SLM's own vault (``services.slm_vault``, run here over in-memory rows
with its real envelope); the fake System vault below stands for what an earlier version left in the main
backend's vault, which is read as a fallback only.

The slm-backend root conftest stubs ``sqlalchemy`` / ``models.database`` /
``services.encryption`` etc. as MagicMocks for api/* tests. Following the
established real-load pattern
(``user_management/services/sso_secrets_test.py``, #11737/#11794/#10153),
this module swaps in the REAL sqlalchemy + product modules at import time,
binds what it needs, then restores the stubs so sibling test files are
unaffected.

The System vault itself (a separate service, autobot-backend) is faked with
an in-memory ``_FakeVault`` double patched onto the real, loaded
``user_management.services.vault_client`` module — this exercises the
actual name-lookup / create / read / delete logic in
``system_secrets_vault.py`` without any live HTTP dependency.
"""

import importlib
import importlib.util
import os
import sys
import uuid
from pathlib import Path

import pytest
from _service_stubs import real_orm_import

_SLM_ROOT = Path(__file__).parent.parent
for _p in (str(_SLM_ROOT), str(_SLM_ROOT.parent)):  # slm root + repo root (autobot_shared)
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.path.insert(0, str(_SLM_ROOT / "tests"))
import test_slm_vault_double as _slm_double  # noqa: E402  (#22630: the SLM vault over in-memory rows)

_TYPE_SYSTEM = "system-secret"

os.environ.setdefault("SLM_ENCRYPTION_KEY", "unit-test-encryption-key-0123456789abcdef")

_SWAP_PREFIXES = ("sqlalchemy", "aiosqlite")
_SWAP_KEYS = (
    "models.database",
    "models.backend_copy_tombstone",
    "services.encryption",
    "services.system_secrets_vault",
    "user_management.services.vault_client",
)


def _is_swap_key(name: str) -> bool:
    return name in _SWAP_KEYS or any(name == p or name.startswith(p + ".") for p in _SWAP_PREFIXES)


def _load_real_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    with _slm_double.import_seams():  # the consumers' ``from services import slm_vault`` style imports resolve
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


real_modules_swapped = real_orm_import().real_modules_swapped

_orig_modules = {name: mod for name, mod in sys.modules.items() if _is_swap_key(name)}
for _name in list(_orig_modules):
    del sys.modules[_name]
try:
    for _name in (
        "sqlalchemy",
        "sqlalchemy.ext.asyncio",
        "sqlalchemy.orm",
        "sqlalchemy.dialects.sqlite.aiosqlite",
    ):
        importlib.import_module(_name)

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    _real_md = _load_real_module("models.database", _SLM_ROOT / "models" / "database.py")
    _load_real_module("models.backend_copy_tombstone", _SLM_ROOT / "models" / "backend_copy_tombstone.py")  # #23199
    _real_enc = _load_real_module("services.encryption", _SLM_ROOT / "services" / "encryption.py")
    _real_vc = _load_real_module(
        "user_management.services.vault_client",
        _SLM_ROOT / "user_management" / "services" / "vault_client.py",
    )
    _real_ssv = _load_real_module(
        "services.system_secrets_vault",
        _SLM_ROOT / "services" / "system_secrets_vault.py",
    )

    Base = _real_md.Base
    SystemSecret = _real_md.SystemSecret
    encrypt_data = _real_enc.encrypt_data
    ssv = _real_ssv

    _REAL_MODULES = {name: mod for name, mod in sys.modules.items() if _is_swap_key(name)}
finally:
    for _name in [name for name in sys.modules if _is_swap_key(name)]:
        del sys.modules[_name]
    for _name, _mod in _orig_modules.items():
        sys.modules[_name] = _mod


class _FakeVault:
    """In-memory double for the System vault's HTTP surface (name -> plaintext)."""

    def __init__(self) -> None:
        self.entries: dict[uuid.UUID, dict] = {}
        self.configured = True

    def is_configured(self) -> bool:
        return self.configured

    async def vault_create(self, name: str, secret_type: str, value: str) -> dict:
        secret_id = uuid.uuid4()
        self.entries[secret_id] = {"id": str(secret_id), "name": name, "value": value, "type": secret_type}
        return self.entries[secret_id]

    async def vault_read(self, secret_id: uuid.UUID) -> str:
        entry = self.entries.get(secret_id)
        if entry is None:
            raise _real_vc.VaultSecretNotFound(str(secret_id))
        return entry["value"]

    async def vault_list(self) -> list:
        return list(self.entries.values())

    async def vault_rotate(self, secret_id: uuid.UUID, new_value: str) -> dict:
        entry = self.entries.get(secret_id)
        if entry is None:
            raise _real_vc.VaultSecretNotFound(str(secret_id))
        entry["value"] = new_value
        return entry

    async def vault_delete(self, secret_id: uuid.UUID) -> None:
        self.entries.pop(secret_id, None)


@pytest.fixture
def fake_vault(monkeypatch):
    """Patch the real, loaded vault_client's module-level functions with a fake."""
    with real_modules_swapped(_REAL_MODULES):
        fv = _FakeVault()
        monkeypatch.setattr(_real_vc, "is_configured", fv.is_configured)
        monkeypatch.setattr(_real_vc, "vault_create", fv.vault_create)
        monkeypatch.setattr(_real_vc, "vault_read", fv.vault_read)
        monkeypatch.setattr(_real_vc, "vault_list", fv.vault_list)
        monkeypatch.setattr(_real_vc, "vault_rotate", fv.vault_rotate)
        monkeypatch.setattr(_real_vc, "vault_delete", fv.vault_delete)
        fv.slm = _slm_double.install(monkeypatch)
        yield fv


@pytest.fixture
async def async_session():
    with real_modules_swapped(_REAL_MODULES):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async_session_maker = sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
            engine, class_=AsyncSession, expire_on_commit=False
        )
        async with async_session_maker() as session:
            yield session
        await engine.dispose()


async def _add_legacy(session, key: str, value: str) -> None:
    with real_modules_swapped(_REAL_MODULES):
        session.add(SystemSecret(key=key, encrypted_value=encrypt_data(value), category="system"))
        await session.commit()


class TestIsMigratable:
    def test_irreducible_key_rejected(self):
        with real_modules_swapped(_REAL_MODULES):
            assert ssv.is_migratable("autobot_internal_api_key") is False

    def test_sso_prefixed_key_accepted_it_moves_through_the_same_approved_migration(self):
        with real_modules_swapped(_REAL_MODULES):
            assert ssv.is_migratable(f"sso:provider:{uuid.uuid4()}:client_secret") is True

    def test_ordinary_key_accepted(self):
        with real_modules_swapped(_REAL_MODULES):
            assert ssv.is_migratable("hf_token") is True


class TestRetrieveSecret:
    @pytest.mark.asyncio
    async def test_slm_vault_first_when_present(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "legacy-value")
            await fake_vault.vault_create("hf_token", "system-secret", "stale-main-vault-value")
            await fake_vault.slm.module.set_secret(
                None, "hf_token", "slm-vault-value", secret_type=_TYPE_SYSTEM
            )  # pragma: allowlist secret

            assert await ssv.retrieve_secret(async_session, "hf_token") == "slm-vault-value"

    @pytest.mark.asyncio
    async def test_a_rotation_in_the_slm_vault_is_served_on_the_next_read(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            slm = fake_vault.slm.module
            await slm.set_secret(None, "hf_token", "before", secret_type=_TYPE_SYSTEM)
            assert await ssv.retrieve_secret(async_session, "hf_token") == "before"
            await slm.set_secret(None, "hf_token", "after", secret_type=_TYPE_SYSTEM)
            assert await ssv.retrieve_secret(async_session, "hf_token") == "after"

    @pytest.mark.asyncio
    async def test_legacy_row_is_read_until_the_key_is_migrated(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "legacy-value")
            await fake_vault.vault_create("hf_token", "system-secret", "stale-main-vault-value")

            assert await ssv.retrieve_secret(async_session, "hf_token") == "legacy-value"

    @pytest.mark.asyncio
    async def test_an_unreadable_vault_entry_refuses_instead_of_serving_the_legacy_row(
        self, async_session, fake_vault, monkeypatch
    ):
        with real_modules_swapped(_REAL_MODULES):
            slm = fake_vault.slm.module
            await _add_legacy(async_session, "hf_token", "superseded-legacy")
            await slm.set_secret(None, "hf_token", "current", secret_type=_TYPE_SYSTEM)
            monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

            with pytest.raises(slm.SlmVaultUnavailable):
                await ssv.retrieve_secret(async_session, "hf_token")

    @pytest.mark.asyncio
    async def test_an_unmigrated_key_still_falls_back_when_the_root_key_is_unusable(
        self, async_session, fake_vault, monkeypatch
    ):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "legacy-value")
            monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

            assert await ssv.retrieve_secret(async_session, "hf_token") == "legacy-value"

    @pytest.mark.asyncio
    async def test_falls_back_to_vault_when_legacy_absent(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("hf_token", "system-secret", "vault-only-value")
            value = await ssv.retrieve_secret(async_session, "hf_token")
            assert value == "vault-only-value"

    @pytest.mark.asyncio
    async def test_returns_none_when_absent_everywhere(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.retrieve_secret(async_session, "nonexistent_key") is None

    @pytest.mark.asyncio
    async def test_irreducible_key_never_reads_vault(self, async_session, fake_vault):
        """Even if a vault entry somehow exists under this name, it must never be read."""
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("autobot_internal_api_key", "system-secret", "should-never-surface")
            assert await ssv.retrieve_secret(async_session, "autobot_internal_api_key") is None

    @pytest.mark.asyncio
    async def test_not_configured_returns_none_without_legacy(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            fake_vault.configured = False
            assert await ssv.retrieve_secret(async_session, "hf_token") is None


class TestMigrateKeyToVault:
    @pytest.mark.asyncio
    async def test_migrates_eligible_key_into_the_slm_vault(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "the-hf-token")
            migrated = await ssv.migrate_key_to_vault(async_session, "hf_token", actor="admin-1")
            assert migrated is True
            assert fake_vault.slm.names() == ["hf_token"]
            assert await fake_vault.slm.module.get_secret(None, "hf_token") == "the-hf-token"
            assert [(e["resource"], e["actor"], e["operation"]) for e in fake_vault.slm.audit] == [
                ("hf_token", "admin-1", "migrate")
            ]
            assert await fake_vault.vault_list() == []  # nothing reaches the main backend's vault

    @pytest.mark.asyncio
    async def test_the_legacy_row_is_kept(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "the-hf-token")
            await ssv.migrate_key_to_vault(async_session, "hf_token")
            assert await ssv._legacy_get(async_session, "hf_token") == "the-hf-token"

    @pytest.mark.asyncio
    async def test_second_run_is_a_noop(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "the-hf-token")
            first = await ssv.migrate_key_to_vault(async_session, "hf_token")
            second = await ssv.migrate_key_to_vault(async_session, "hf_token")
            assert first is True
            assert second is False  # already migrated — no second audit entry
            assert len(fake_vault.slm.audit) == 1

    @pytest.mark.asyncio
    async def test_a_value_written_after_the_absence_check_is_never_replaced(self, async_session, fake_vault):
        """The vault already holds a newer value when the copy writes: create-only leaves it alone."""
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "the-hf-token")
            await fake_vault.slm.module.set_secret(
                None, "hf_token", "newer", secret_type="system-secret"  # pragma: allowlist secret
            )
            assert await ssv._create_in_vault(async_session, "hf_token", "the-hf-token", None) is False
            assert await fake_vault.slm.module.get_secret(None, "hf_token") == "newer"

    @pytest.mark.asyncio
    async def test_skips_irreducible_key(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "autobot_internal_api_key", "the-internal-key")
            migrated = await ssv.migrate_key_to_vault(async_session, "autobot_internal_api_key")
            assert migrated is False
            assert fake_vault.slm.names() == []

    @pytest.mark.asyncio
    async def test_an_sso_prefixed_key_migrates_under_the_sso_type_and_category(self, async_session, fake_vault):
        provider_id = uuid.uuid4()
        key = f"sso:provider:{provider_id}:client_secret"
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, key, "sso-secret-value")
            migrated = await ssv.migrate_key_to_vault(async_session, key)
            assert migrated is True
            assert fake_vault.slm.names() == [key]
            assert (fake_vault.slm.rows[key].secret_type, fake_vault.slm.rows[key].category) == (
                "sso-credential",
                "sso",
            )

    @pytest.mark.asyncio
    async def test_absent_legacy_key_not_migrated(self, async_session, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            migrated = await ssv.migrate_key_to_vault(async_session, "hf_token")
            assert migrated is False

    @pytest.mark.asyncio
    async def test_vault_not_configured_skips(self, async_session, fake_vault, monkeypatch):
        with real_modules_swapped(_REAL_MODULES):
            await _add_legacy(async_session, "hf_token", "the-hf-token")
            monkeypatch.delenv(_slm_double.ROOT_KEY_ENV)
            migrated = await ssv.migrate_key_to_vault(async_session, "hf_token")
            assert migrated is False


class TestDeleteVaultCopy:
    @pytest.mark.asyncio
    async def test_revoked_secret_cannot_resurrect(self, async_session, fake_vault):
        """Delete the main-vault copy an earlier version left => retrieve_secret finds it nowhere."""
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("hf_token", "system-secret", "the-hf-token")
            assert await ssv.retrieve_secret(async_session, "hf_token") == "the-hf-token"

            await ssv.delete_vault_copy("hf_token")

            assert await ssv.retrieve_secret(async_session, "hf_token") is None

    @pytest.mark.asyncio
    async def test_a_copy_that_cannot_be_removed_fails_the_delete(self, fake_vault, monkeypatch):
        """A backend failure other than 404 must not read as "deleted": the caller keeps its references."""
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("hf_token", "system-secret", "the-hf-token")

            async def refused(secret_id):
                raise _real_vc.VaultClientError("HTTP 500")

            monkeypatch.setattr(_real_vc, "vault_delete", refused)
            with pytest.raises(_real_vc.VaultClientError):
                await ssv.delete_vault_copy("hf_token")
            assert len(fake_vault.entries) == 1

    @pytest.mark.asyncio
    async def test_delete_vault_copy_is_idempotent(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await ssv.delete_vault_copy("never_existed")  # must not raise
            await ssv.delete_vault_copy("never_existed")

    @pytest.mark.asyncio
    async def test_delete_vault_copy_never_touches_irreducible_key(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("autobot_internal_api_key", "system-secret", "value")
            await ssv.delete_vault_copy("autobot_internal_api_key")
            # Entry untouched (guard returns before ever calling vault_delete).
            entries = await fake_vault.vault_list()
            assert any(e["name"] == "autobot_internal_api_key" for e in entries)


class TestNoSecretValueLogged:
    @pytest.mark.asyncio
    async def test_migrate_logging_never_includes_secret_value(self, async_session, fake_vault, caplog):
        with real_modules_swapped(_REAL_MODULES):
            secret_value = "super-secret-plaintext-marker-xyz"
            await _add_legacy(async_session, "hf_token", secret_value)
            with caplog.at_level("INFO"):
                await ssv.migrate_key_to_vault(async_session, "hf_token")
            for record in caplog.records:
                assert secret_value not in record.getMessage()

    @pytest.mark.asyncio
    async def test_retrieve_logging_never_includes_secret_value(self, async_session, fake_vault, caplog):
        with real_modules_swapped(_REAL_MODULES):
            secret_value = "another-secret-plaintext-marker-abc"
            await fake_vault.vault_create("hf_token", "system-secret", secret_value)
            with caplog.at_level("INFO"):
                value = await ssv.retrieve_secret(async_session, "hf_token")
            assert value == secret_value
            for record in caplog.records:
                assert secret_value not in record.getMessage()


class TestMirrorSecretToVault:
    """``mirror_secret_to_vault`` writes an SLM-generated secret into the SLM vault, best-effort (#22630)."""

    @pytest.mark.asyncio
    async def test_create_writes_the_slm_vault_entry_and_nothing_to_the_main_vault(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.mirror_secret_to_vault("hf_token", "v1", actor="slm-generated") is True
            assert fake_vault.slm.names() == ["hf_token"]
            assert await fake_vault.slm.module.get_secret(None, "hf_token") == "v1"
            assert await fake_vault.vault_list() == []

    @pytest.mark.asyncio
    async def test_an_existing_entry_is_never_replaced_by_the_generated_value(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.mirror_secret_to_vault("hf_token", "v1") is True
            assert await ssv.mirror_secret_to_vault("hf_token", "v2") is False  # create-only: the first value stands
            assert fake_vault.slm.names() == ["hf_token"]
            assert await fake_vault.slm.module.get_secret(None, "hf_token") == "v1"
            assert [e["operation"] for e in fake_vault.slm.audit] == ["set"]

    @pytest.mark.asyncio
    async def test_no_op_when_the_vault_is_not_configured(self, fake_vault, monkeypatch):
        with real_modules_swapped(_REAL_MODULES):
            monkeypatch.delenv(_slm_double.ROOT_KEY_ENV)
            assert await ssv.mirror_secret_to_vault("hf_token", "v1") is False
            assert fake_vault.slm.names() == []

    @pytest.mark.asyncio
    async def test_a_failed_write_is_reported_not_raised(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            fake_vault.slm.audit_fails = True
            assert await ssv.mirror_secret_to_vault("hf_token", "v1") is False

    @pytest.mark.asyncio
    async def test_irreducible_key_is_never_mirrored(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.mirror_secret_to_vault("autobot_internal_api_key", "v1") is False
            assert fake_vault.slm.names() == []

    @pytest.mark.asyncio
    async def test_sso_prefixed_key_is_never_mirrored(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.mirror_secret_to_vault(f"sso:provider:{uuid.uuid4()}:client_secret", "v1") is False
            assert fake_vault.slm.names() == []


class TestMainVaultFallbackLookup:
    """The main-vault copy is still looked up by name for the fallback read and the delete (#14759 guards)."""

    @pytest.mark.asyncio
    async def test_delete_never_removes_a_foreign_entry_sharing_the_name(self, fake_vault):
        """Deleting an SLM secret must not delete another subsystem's credential."""
        with real_modules_swapped(_REAL_MODULES):
            await _real_vc.vault_create("OPENAI_API_KEY", "api_key", "the-real-provider-key")

            await ssv.delete_vault_copy("OPENAI_API_KEY")

            assert len(fake_vault.entries) == 1, "a foreign vault entry was deleted"
            assert list(fake_vault.entries.values())[0]["value"] == "the-real-provider-key"

    @pytest.mark.asyncio
    async def test_a_malformed_or_non_string_vault_id_does_not_raise(self, async_session, fake_vault):
        """uuid.UUID raises AttributeError on an int and TypeError on None; the lookup is best-effort."""
        with real_modules_swapped(_REAL_MODULES):
            for bad in ("not-a-uuid", None, 12345, ["a", "b"]):
                fake_vault.entries.clear()
                fake_vault.entries[uuid.uuid4()] = {"id": bad, "name": "hf_token", "type": "system-secret"}
                assert await ssv.retrieve_secret(async_session, "hf_token") is None
                await ssv.delete_vault_copy("hf_token")

    @pytest.mark.asyncio
    async def test_a_404_on_the_listing_is_a_failed_lookup_never_a_miss(self, async_session, fake_vault, monkeypatch):
        """The collection 404 never established whether a copy exists: the read and the delete both refuse."""
        with real_modules_swapped(_REAL_MODULES):

            async def no_collection():
                raise _real_vc.VaultSecretNotFound("secret not found at the listing")

            monkeypatch.setattr(_real_vc, "vault_list", no_collection)
            with pytest.raises(fake_vault.slm.module.SlmVaultError):
                await ssv.retrieve_secret(async_session, "hf_token")
            with pytest.raises(_real_vc.VaultClientError):
                await ssv.delete_vault_copy("hf_token")

    @pytest.mark.asyncio
    async def test_an_empty_listing_and_an_item_404_stay_misses(self, async_session, fake_vault, monkeypatch):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.retrieve_secret(async_session, "hf_token") is None  # an empty listing

            await fake_vault.vault_create("hf_token", "system-secret", "gone-between-list-and-read")

            async def vanished(secret_id):
                raise _real_vc.VaultSecretNotFound(str(secret_id))

            monkeypatch.setattr(_real_vc, "vault_read", vanished)
            assert await ssv.retrieve_secret(async_session, "hf_token") is None  # the item 404


class TestDeleteVaultCopyWithoutCredentials:
    """#23199: a delete that cannot look for the main-backend copy says so, instead of silently skipping it."""

    @pytest.mark.asyncio
    async def test_unconfigured_node_reports_a_possible_copy(self, monkeypatch):
        with real_modules_swapped(_REAL_MODULES):
            monkeypatch.setattr(_real_vc, "is_configured", lambda: False)
            assert await ssv.delete_vault_copy("hf_token") is True

    @pytest.mark.asyncio
    async def test_the_auth_bootstrap_key_never_has_a_copy(self, monkeypatch):
        with real_modules_swapped(_REAL_MODULES):
            monkeypatch.setattr(_real_vc, "is_configured", lambda: False)
            assert await ssv.delete_vault_copy("autobot_internal_api_key") is False

    @pytest.mark.asyncio
    async def test_a_consulted_backend_reports_no_possible_copy(self, fake_vault):
        with real_modules_swapped(_REAL_MODULES):
            assert await ssv.delete_vault_copy("never_existed") is False

    @pytest.mark.asyncio
    async def test_the_removal_proposal_names_the_key_and_never_a_value(self, monkeypatch):
        import sys
        import types
        from unittest.mock import AsyncMock, MagicMock

        post = AsyncMock(return_value=MagicMock(status_code=201, json=lambda: {"approval_id": "a"}))
        client = types.ModuleType("services.slm_approval_client")
        client.ApprovalRefused, client.post_to_queue = type("ApprovalRefused", (Exception,), {}), post
        monkeypatch.setitem(sys.modules, "services.slm_approval_client", client)
        _slm_double._make_packages_importable(monkeypatch)  # the local import needs the real autobot_shared package
        with real_modules_swapped(_REAL_MODULES):
            await ssv.propose_remote_copy_removal("hf_token")

        path, body = post.await_args.args
        assert body["action"] == ssv.REMOTE_COPY_REMOVE_ACTION and body["keys"] == ["hf_token"]
        assert set(body) == {"action", "node_id", "keys"}


class TestBackendCopyTombstone:
    """#23199 over a real SQLite session: the tombstone's insert, lookup, commit and rollback (the backend is faked)."""

    @pytest.mark.asyncio
    async def test_a_committed_tombstone_blocks_the_copy_read_and_a_rolled_back_one_does_not(
        self, async_session, fake_vault
    ):
        with real_modules_swapped(_REAL_MODULES):
            await fake_vault.vault_create("hf_token", "system-secret", "main-copy")
            await ssv.record_backend_copy_tombstone(async_session, "hf_token", "admin-1")
            await ssv.record_backend_copy_tombstone(async_session, "hf_token", "admin-2")  # found: no second row
            await async_session.rollback()  # the delete failed with it
            assert await ssv.retrieve_secret(async_session, "hf_token") == "main-copy"

            await ssv.record_backend_copy_tombstone(async_session, "hf_token", "admin-1")
            await async_session.commit()
            assert await ssv.retrieve_secret(async_session, "hf_token") is None
