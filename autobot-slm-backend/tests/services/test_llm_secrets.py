# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for LLM provider api_key storage in the SLM's own vault (#10503, #22630).

#22630: keys are sealed into the SLM vault (``services.slm_vault``, run here over in-memory rows with its
real envelope; ``tests/test_slm_vault_double.py``) and checked by KEY NAME. The stubbed ``vault_client`` below
stands for the main backend's vault an earlier version wrote to, read as a fallback only.

Loads ``llm_secrets.py`` directly via importlib, stubs out the
``vault_client`` module, and drives the public functions in isolation
so no live autobot-backend or DB is required.

Stub strategy: llm_secrets.py holds ``vault_client`` as a module attribute bound at load to whatever stub is
live then (``sys.modules[_UVC_KEY]``, whether this file or test_sso_vault_client.py registered it first).
All tests operate on that bound object (the ``uvc`` fixture), so patching it is what the module sees.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.fake_credentials import openai_api_key

_BACKEND = Path(__file__).parent.parent.parent
import test_slm_vault_double as _slm_double  # noqa: E402
from test_slm_vault_double import install as _install_slm_vault  # noqa: E402

_TYPE_LLM = "llm-api-key"
_V1, _V2 = "sk-first", "sk-second"  # pragma: allowlist secret

_UVC_KEY = "user_management.services.vault_client"

# ---------------------------------------------------------------------------
# One-time sys.modules stubs (idempotent — safe to run alongside other test
# files that install their own stubs for the same keys).
# ---------------------------------------------------------------------------

if "aiohttp" not in sys.modules:
    sys.modules["aiohttp"] = MagicMock()

if "autobot_shared.http_client" not in sys.modules:
    _hs = types.ModuleType("autobot_shared.http_client")
    _hs.sign_request = lambda *a, **kw: {}  # type: ignore[attr-defined]
    sys.modules["autobot_shared.http_client"] = _hs
    sys.modules.setdefault("autobot_shared", types.ModuleType("autobot_shared"))

if _UVC_KEY not in sys.modules:
    _stub = types.ModuleType(_UVC_KEY)
    sys.modules[_UVC_KEY] = _stub

# Ensure required attributes exist on whatever stub is live.
_live = sys.modules[_UVC_KEY]
for _attr, _default in [
    ("vault_create", AsyncMock()),
    ("vault_rotate", AsyncMock()),
    ("vault_read", AsyncMock()),
    ("vault_delete", AsyncMock()),
    ("vault_list", AsyncMock()),
    ("VaultClientError", Exception),
    ("VaultSecretNotFound", Exception),
    ("is_configured", lambda: False),
]:
    if not hasattr(_live, _attr):
        setattr(_live, _attr, _default)

sys.modules.setdefault("user_management.services", types.ModuleType("user_management.services"))
sys.modules.setdefault("user_management", types.ModuleType("user_management"))

# Always install the real-behaviour encryption stub so decrypt_data / encrypt_data
# return strings, not MagicMock instances, even if another test file already put
# a MagicMock at this key.
_enc = types.ModuleType("services.encryption")
_enc.encrypt_data = lambda v: f"ENC[{v}]"  # type: ignore[attr-defined]
_enc.decrypt_data = lambda v: v[4:-1] if v.startswith("ENC[") else v  # type: ignore[attr-defined]
sys.modules["services.encryption"] = _enc
sys.modules.setdefault("services", types.ModuleType("services"))

# ---------------------------------------------------------------------------
# Load the module under test
# ---------------------------------------------------------------------------


def _load_llm_secrets():
    spec = importlib.util.spec_from_file_location(
        "_llm_secrets_under_test",
        _BACKEND / "user_management/services/llm_secrets.py",
    )
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    with _slm_double.import_seams():
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


_llm_sec = _load_llm_secrets()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def uvc():
    """The vault_client stub the module under test holds."""
    return _llm_sec.vault_client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _provider(name: str, api_key: str = "", **extra) -> dict:
    return {"name": name, "api_key": api_key, **extra}


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

_NAME = "llm:provider:openai:api_key"  # pragma: allowlist secret -- the vault entry's name


@pytest.fixture()
def slm(monkeypatch):
    """The SLM vault over in-memory rows, with its real envelope."""
    return _install_slm_vault(monkeypatch, _llm_sec)


def _store(slm_double, name: str, value: str):
    return slm_double.module.set_secret(
        None, name, value, secret_type=_TYPE_LLM, actor="admin-1"
    )  # pragma: allowlist secret


# ---------------------------------------------------------------------------
# store_provider_api_key
# ---------------------------------------------------------------------------


class TestStoreProviderApiKey:
    @pytest.mark.asyncio
    async def test_no_api_key_returns_dict_unchanged(self, slm):
        d = _provider("openai")
        assert await _llm_sec.store_provider_api_key("openai", d) == d
        assert slm.names() == []

    @pytest.mark.asyncio
    async def test_the_key_is_sealed_in_the_slm_vault_by_name(self, slm):
        result = await _llm_sec.store_provider_api_key(
            "openai", _provider("openai", api_key="sk-abc", api_key_vault_id=str(uuid.uuid4())), actor="admin-1"
        )

        assert slm.names() == [_NAME]
        assert "sk-abc" not in repr(slm.rows[_NAME].sealed_value) + repr(slm.rows[_NAME].wrapped_dek)
        assert "api_key" not in result and "api_key_vault_id" in result  # kept: a later delete removes that copy
        assert result["api_key_ref"] == _NAME
        assert [(e["resource"], e["actor"], e["operation"]) for e in slm.audit] == [(_NAME, "admin-1", "set")]

    @pytest.mark.asyncio
    async def test_a_rotated_key_is_what_the_consumer_resolves(self, slm):
        await _llm_sec.store_provider_api_key("openai", _provider("openai", api_key=_V1))  # pragma: allowlist secret
        stored = await _llm_sec.store_provider_api_key(
            "openai", _provider("openai", api_key=_V2)
        )  # pragma: allowlist secret

        assert await _llm_sec.retrieve_provider_api_key("openai", stored) == "sk-second"
        assert slm.names() == [_NAME], "a rotation must not create a second entry"
        assert [e["operation"] for e in slm.audit] == ["set", "rotate"]
        assert "sk-first" not in repr(slm.audit) and "sk-second" not in repr(slm.audit)

    @pytest.mark.asyncio
    async def test_without_a_vault_the_save_fails_and_nothing_is_stored_inline(self, slm, monkeypatch):
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
        with pytest.raises(slm.module.SlmVaultUnavailable):
            await _llm_sec.store_provider_api_key("openai", _provider("openai", api_key="sk-plain"))
        assert slm.names() == []

    @pytest.mark.asyncio
    async def test_a_name_too_long_for_the_vault_is_refused_before_any_write(self, slm):
        name = "p" * 235  # its vault entry name is 256 characters, one past the column
        with pytest.raises(_llm_sec.ProviderNameTooLong):
            await _llm_sec.store_provider_api_key(name, _provider(name, api_key="sk-x"))
        assert slm.names() == [] and slm.audit == []

    @pytest.mark.asyncio
    async def test_the_longest_name_that_fits_is_stored(self, slm):
        name = "p" * 234  # 255 characters: the column's width
        stored = await _llm_sec.store_provider_api_key(name, _provider(name, api_key="sk-x"))
        assert slm.names() == [stored["api_key_ref"]]

    @pytest.mark.asyncio
    async def test_vault_error_propagates(self, slm):
        slm.audit_fails = True
        with pytest.raises(slm.module.SlmVaultError):
            await _llm_sec.store_provider_api_key("openai", _provider("openai", api_key="sk-x"))


# ---------------------------------------------------------------------------
# retrieve_provider_api_key
# ---------------------------------------------------------------------------


class TestRetrieveProviderApiKey:
    @pytest.mark.asyncio
    async def test_reads_the_slm_vault_first(self, slm, uvc, monkeypatch):
        await _store(slm, _NAME, "from-slm-vault")
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "vault_read", AsyncMock(return_value="stale-main-vault-copy"))
        d = {
            "name": "openai",
            "api_key_ref": _NAME,
            "api_key_vault_id": str(uuid.uuid4()),
            "api_key": "ENC[stale-inline]",  # pragma: allowlist secret
        }
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == "from-slm-vault"

    @pytest.mark.asyncio
    async def test_a_row_the_provider_does_not_reference_is_never_read_by_name(self, slm, uvc, monkeypatch):
        """The generic Secrets API accepts the canonical name: a keyless provider must not resolve to that row."""
        await _store(slm, _NAME, "unrelated-row")
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        assert await _llm_sec.retrieve_provider_api_key("openai", {"name": "openai"}) == ""
        inline = {"name": "openai", "api_key": "ENC[inline]"}  # pragma: allowlist secret
        assert await _llm_sec.retrieve_provider_api_key("openai", inline) == "inline"

    @pytest.mark.asyncio
    async def test_a_referenced_row_that_is_not_an_llm_credential_is_not_read(self, slm, uvc, monkeypatch):
        await slm.module.set_secret(None, _NAME, "a-system-value", secret_type="other-type")  # pragma: allowlist secret
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        d = {"name": "openai", "api_key_ref": _NAME}
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == ""

    @pytest.mark.asyncio
    async def test_falls_back_to_the_earlier_main_vault_copy_until_migrated(self, slm, uvc, monkeypatch):
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "vault_read", AsyncMock(return_value="secret-from-main-vault"))
        d = {"name": "openai", "api_key_vault_id": str(uuid.uuid4())}
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == "secret-from-main-vault"

    @pytest.mark.asyncio
    async def test_falls_back_to_inline_as_a_read_only_path(self, slm, uvc, monkeypatch):
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        d = {"name": "openai", "api_key": "ENC[my-secret]"}
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == "my-secret"

    @pytest.mark.asyncio
    async def test_an_unreadable_vault_entry_refuses_instead_of_serving_the_inline_copy(self, slm, uvc, monkeypatch):
        await _store(slm, _NAME, "current-in-vault")
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        d = {"name": "openai", "api_key_ref": _NAME, "api_key": "ENC[superseded-inline]"}  # pragma: allowlist secret
        with pytest.raises(slm.module.SlmVaultUnavailable):
            await _llm_sec.retrieve_provider_api_key("openai", d)

    @pytest.mark.asyncio
    async def test_an_unmigrated_key_still_falls_back_when_the_root_key_is_unusable(self, slm, uvc, monkeypatch):
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        d = {"name": "openai", "api_key": "ENC[inline-only]"}  # pragma: allowlist secret
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == "inline-only"

    @pytest.mark.asyncio
    async def test_empty_string_when_no_key(self, slm, uvc, monkeypatch):
        monkeypatch.setattr(uvc, "is_configured", lambda: False)
        assert await _llm_sec.retrieve_provider_api_key("openai", {"name": "openai"}) == ""

    @pytest.mark.asyncio
    async def test_main_vault_not_found_falls_back_to_inline(self, slm, uvc, monkeypatch):
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "vault_read", AsyncMock(side_effect=uvc.VaultSecretNotFound("gone")))
        d = {"name": "openai", "api_key_vault_id": str(uuid.uuid4()), "api_key": "ENC[fallback]"}
        assert await _llm_sec.retrieve_provider_api_key("openai", d) == "fallback"


# ---------------------------------------------------------------------------
# delete_provider_api_key
# ---------------------------------------------------------------------------


class TestDeleteProviderApiKey:
    @pytest.mark.asyncio
    async def test_delete_removes_the_slm_vault_entry_and_audits_it(self, slm):
        await _store(slm, _NAME, "sk-gone")
        await _llm_sec.delete_provider_api_key("openai", {"api_key_ref": _NAME}, actor="admin-2")
        assert slm.names() == []
        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin-1", "set"), ("admin-2", "delete")]

    @pytest.mark.asyncio
    async def test_an_admin_delete_removes_every_copy_so_the_key_cannot_resurrect(self, slm, uvc, monkeypatch):
        """#10337: the vault entry, the earlier main-backend copy and the inline value all go (same rule as SSO)."""
        copy_id = uuid.uuid4()
        removed = AsyncMock(return_value=True)
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "delete_backend_copy", removed, raising=False)
        await _store(slm, _NAME, "sk-gone")
        stored = _provider("openai", "ENC[sk-gone]", api_key_vault_id=str(copy_id), api_key_ref=_NAME, keep="me")
        await _llm_sec.delete_provider_api_key("openai", stored, actor="admin-2")
        removed.assert_awaited_once_with(copy_id)
        assert slm.names() == []
        assert stored == {"name": "openai", "keep": "me"}
        assert await _llm_sec.retrieve_provider_api_key("openai", stored) == ""

    @pytest.mark.asyncio
    async def test_a_deferred_backend_copy_is_handed_back_not_deleted(self, slm, uvc, monkeypatch):
        """#23200: with ``deferred`` the external delete is the caller's, after its commit; the refs still go."""
        copy_id = uuid.uuid4()
        removed = AsyncMock(return_value=True)
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "delete_backend_copy", removed, raising=False)
        stored = _provider("openai", "", api_key_vault_id=str(copy_id), keep="me")
        deferred: list[uuid.UUID] = []
        session = object()
        await _llm_sec.delete_provider_legacy_copy(
            "openai", stored, vault_row_removed=False, actor="admin-2", db=session, deferred=deferred
        )
        assert slm.attempt_sessions == [session]  # the entry is finished by the save's own session (#22656)
        removed.assert_not_awaited()
        assert deferred == [copy_id] and stored == {"name": "openai", "keep": "me"}
        # audited as scheduled now; the drain audits ``delete`` when the external call actually runs (#23200)
        assert [(e["operation"], e["actor"], e["store"]) for e in slm.audit] == [
            ("delete-scheduled", "admin-2", "main-backend")
        ]

    @pytest.mark.asyncio
    async def test_a_malformed_backend_copy_id_is_no_copy_and_makes_no_backend_call(self, slm, uvc, monkeypatch):
        removed = AsyncMock(return_value=True)
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "delete_backend_copy", removed, raising=False)
        stored = _provider("openai", "", api_key_vault_id="not-a-uuid", keep="me")
        await _llm_sec.delete_provider_legacy_copy("openai", stored, vault_row_removed=False, actor="admin-2")
        removed.assert_not_awaited()
        assert stored == {"name": "openai", "keep": "me"}

    @pytest.mark.asyncio
    async def test_a_malformed_backend_copy_id_on_the_read_path_is_no_copy_and_makes_no_backend_call(
        self, slm, uvc, monkeypatch
    ):
        read = AsyncMock(return_value="sk-copy")
        monkeypatch.setattr(uvc, "is_configured", lambda: True)
        monkeypatch.setattr(uvc, "vault_read", read)
        stored = _provider("openai", "", api_key_vault_id="not-a-uuid")
        assert await _llm_sec.retrieve_provider_api_key("openai", stored) == ""
        read.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_deleting_a_legacy_only_key_is_audited_with_its_store(self, slm):
        """No vault entry, only the inline value: the admin's delete still leaves one audit entry."""
        stored = _provider("openai", "ENC[sk-gone]", keep="me")
        await _llm_sec.delete_provider_api_key("openai", stored, actor="admin-2")
        assert [(e["resource"], e["actor"], e["operation"], e.get("store")) for e in slm.audit] == [
            (_NAME, "admin-2", "delete", "legacy")
        ]
        assert "sk-gone" not in repr(slm.audit) and stored == {"name": "openai", "keep": "me"}

    @pytest.mark.asyncio
    async def test_a_vault_entry_and_an_inline_value_are_one_audited_delete(self, slm):
        await _store(slm, _NAME, "sk-gone")
        stored = _provider("openai", "ENC[old]", api_key_ref=_NAME)
        await _llm_sec.delete_provider_api_key("openai", stored, actor="admin-2")
        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin-1", "set"), ("admin-2", "delete")]
        assert slm.names() == [] and "api_key" not in stored and "api_key_ref" not in stored  # both copies are gone
        assert slm.audit[-1].get("store") != "legacy"  # the vault delete wrote the entry, not the legacy path

    @pytest.mark.asyncio
    async def test_delete_removes_only_the_entry_the_stored_reference_names_never_one_found_by_name(self, slm):
        """#17858: a row that merely carries the provider's name is not what the entry references."""
        other = "llm:provider:renamed:api_key"  # pragma: allowlist secret
        await _store(slm, _NAME, "sk-same-name")
        await _store(slm, other, "sk-referenced")
        await _llm_sec.delete_provider_api_key("openai", {"api_key_ref": other}, actor="admin-2")
        assert slm.names() == [_NAME]
        assert [(e["resource"], e["operation"]) for e in slm.audit][-1] == (other, "delete")

    @pytest.mark.asyncio
    async def test_an_entry_without_a_reference_deletes_no_vault_row(self, slm):
        await _store(slm, _NAME, "sk-same-name")
        await _llm_sec.delete_provider_api_key("openai", {"name": "openai"}, actor="admin-2")
        assert slm.names() == [_NAME]

    @pytest.mark.asyncio
    async def test_no_op_when_not_configured(self, slm, monkeypatch):
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
        await _llm_sec.delete_provider_api_key("openai", {})
        assert slm.audit == []

    @pytest.mark.asyncio
    async def test_a_delete_with_an_unusable_root_key_still_removes_the_entry(self, slm, monkeypatch):
        """#22630: a delete needs no key; skipping it would leave the entry to resurrect once the key returns."""
        await _store(slm, _NAME, "sk-gone")
        monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
        await _llm_sec.delete_provider_api_key("openai", {"api_key_ref": _NAME}, actor="admin-2")
        assert slm.names() == []
        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin-1", "set"), ("admin-2", "delete")]


# ---------------------------------------------------------------------------
# GET -> PUT round-trip (#17826)
# ---------------------------------------------------------------------------

_REAL_KEY = openai_api_key(body="live-7f3a9c21e4b8d605b3f2")
_NEW_KEY = "sk-new-key-0001"  # nosec B105  # pragma: allowlist secret
_REFS = ("api_key", "api_key_vault_id", "api_key_ref")


def _client_round_trip(stored: dict, **edits) -> dict:
    """What the settings page sends back: the GET view, one unrelated edit, the
    model's empty ``api_key`` default -- exactly what ``LLMProviderConfig`` emits."""
    view = _llm_sec.public_provider_view({**stored, "api_key": _REAL_KEY})
    assert not set(_REFS) & set(view), f"GET view carries a secret field: {sorted(set(_REFS) & set(view))}"
    assert _REAL_KEY[:4] not in repr(view) and _REAL_KEY[-4:] not in repr(view), "GET view leaks key material"
    return {**view, "api_key": "", **edits}


class TestRoundTripLeavesTheStoredKeyUntouched:
    @pytest.mark.asyncio
    async def test_vault_path(self, slm):
        stored = _provider("openai", enabled=True, model="gpt", api_key_ref=_NAME)
        stored.pop("api_key")

        merged = await _llm_sec.merge_provider_secret("openai", _client_round_trip(stored, enabled=False), stored)

        assert {k: merged.get(k) for k in _REFS} == {k: stored.get(k) for k in _REFS}
        assert merged["enabled"] is False, "the unrelated edit must still land"
        assert slm.audit == [], "a save with no new key must not touch the vault"

    @pytest.mark.asyncio
    async def test_a_key_stored_by_an_earlier_version_is_carried_through_untouched(self, slm):
        stored = _provider("openai", api_key=f"ENC[{_REAL_KEY}]", enabled=True)

        merged = await _llm_sec.merge_provider_secret("openai", _client_round_trip(stored, enabled=False), stored)

        assert merged["api_key"] == stored["api_key"], "inline ciphertext must be byte-identical after a no-key save"
        assert slm.audit == []


class TestMergeProviderSecret:
    # "**********" / "***": the canonical placeholders every redactor now emits (#19337).
    @pytest.mark.parametrize(
        "mask", [f"{_REAL_KEY[:4]}...{_REAL_KEY[-4:]}", "****", "**********", "***", "***REDACTED***", "<redacted>"]
    )
    @pytest.mark.asyncio
    async def test_a_display_mask_is_refused_not_stored(self, slm, mask):
        """A tab loaded before #17826 still holds masks; the old masking shape must not reach the vault."""
        stored = {"name": "openai", "api_key_ref": _NAME}
        with pytest.raises(_llm_sec.MaskedKeySubmitted):
            await _llm_sec.merge_provider_secret("openai", {"name": "openai", "api_key": mask}, stored)
        assert slm.names() == [] and slm.audit == []

    @pytest.mark.asyncio
    async def test_a_new_key_rotates_the_stored_secret_rather_than_creating_another(self, slm):
        await _store(slm, _NAME, "sk-old")
        stored = {"name": "openai", "api_key_ref": _NAME}

        merged = await _llm_sec.merge_provider_secret(
            "openai", {"name": "openai", "api_key": _NEW_KEY}, stored, actor="admin-2"
        )

        assert slm.names() == [_NAME]
        assert await _llm_sec.retrieve_provider_api_key("openai", merged) == _NEW_KEY
        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin-1", "set"), ("admin-2", "rotate")]
        assert "api_key" not in merged

    @pytest.mark.asyncio
    async def test_a_provider_with_nothing_stored_saves_without_a_key(self, slm):
        merged = await _llm_sec.merge_provider_secret("ollama", {"name": "ollama", "api_key": ""}, None)
        assert merged == {"name": "ollama"}
        assert slm.audit == []


class TestReviewEdgeCases:
    @pytest.mark.asyncio
    async def test_a_new_key_keeps_the_earlier_copys_id_so_a_later_delete_removes_it(self, slm):
        """Reads stay SLM-first, so the kept id is cleanup metadata only (#22650 review)."""
        copy_id = str(uuid.uuid4())
        stored = {"name": "openai", "api_key_vault_id": copy_id, "api_key_ref": _NAME}

        merged = await _llm_sec.merge_provider_secret("openai", {"name": "openai", "api_key": _NEW_KEY}, stored)

        assert merged["api_key_vault_id"] == copy_id and "api_key" not in merged
        assert merged["api_key_ref"] == _NAME
        assert slm.names() == [_NAME]
