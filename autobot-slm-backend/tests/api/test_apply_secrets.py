# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for the apply-secrets propagation path (#11719).

Covers:
- services.ansible_secrets._SECRET_TO_DEPENDENT_ROLES mapping (hf_token -> tts-worker)
- api.secrets._find_node_ids_for_roles: filters Node.roles JSON column in Python
- api.secrets.apply_secret: 422 when the key has no propagation mapping,
  404 when no node hosts a dependent role, success path runs the playbook
  limited to the matching node_ids
- api.secrets.get_dependent_roles_mapping: exposes the mapping to the frontend
- #22630: a key set through the create/update routes is in the SLM's own vault by name, a rotation is what
  the consumer resolves, and the delete route removes it; each write audits the key name, the actor and the
  operation, never the value (the real ``services/slm_vault.py`` and envelope over in-memory rows)

Loads api/secrets.py directly via importlib with fine-grained stubs (mirrors
tests/api/test_fleet_health.py's pattern) instead of importing the package
normally: this dev host cannot read /etc/autobot/db-credentials.env, which
config.Settings() reads at import time via the real `api` package init.  Real
fastapi + pydantic are kept so FastAPI's response_model validation (run at
route-decoration time) sees genuine pydantic classes rather than MagicMocks —
models/schemas.py is real-loaded for the same reason.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_slm_vault_double as _slm_double  # tests/ is on sys.path via tests/conftest.py
from _slm_secrets_route_loader import load_secrets_route

from testkit.fake_async_session import FakeAsyncSession

_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run(coro):
    """Run an async route handler synchronously in tests."""
    # #13113: asyncio.run() — pytest-asyncio owns the loop lifecycle, so a sync test
    # running before any async test on its worker had no current loop for get_event_loop().
    return asyncio.run(coro)


_secrets_mod = load_secrets_route("_secrets_apply_test")  # the shared loader, tests/_secrets_route_loader.py

_FAKE_USER = {"username": "tester", "is_admin": True}


def _fake_db(rows) -> FakeAsyncSession:
    """Stand-in AsyncSession whose every execute(...) answers `.all()` with *rows* (#11719)."""
    return FakeAsyncSession(default_result=list(rows))


class _FakeExecutor:
    """Stand-in PlaybookExecutor recording the call it received (#11719)."""

    calls: list = []
    result: dict = {"success": True, "output": "ok", "returncode": 0}

    async def execute_playbook(self, **kwargs):
        _FakeExecutor.calls.append(kwargs)
        return _FakeExecutor.result


@pytest.fixture(autouse=True)
def _reset_fake_executor():
    """Patch the *live* services.playbook_executor stub for one test, then restore it.

    _run_apply_secrets does `from services.playbook_executor import
    PlaybookExecutor` lazily at call time, so it resolves against whatever is
    in sys.modules at test-run time (the shared conftest.py stub) — not the
    throwaway stand-in used only while loading api/secrets.py (#11719).
    """
    pb_mod = sys.modules["services.playbook_executor"]
    original = getattr(pb_mod, "PlaybookExecutor", None)
    _FakeExecutor.calls = []
    _FakeExecutor.result = {"success": True, "output": "ok", "returncode": 0}
    pb_mod.PlaybookExecutor = _FakeExecutor
    yield
    if original is not None:
        pb_mod.PlaybookExecutor = original


# ---------------------------------------------------------------------------
# _SECRET_TO_DEPENDENT_ROLES mapping (services/ansible_secrets.py)
# ---------------------------------------------------------------------------


def test_secret_to_dependent_roles_maps_hf_token_to_tts_worker():
    spec = importlib.util.spec_from_file_location(
        "ansible_secrets_standalone", _BACKEND_ROOT / "services" / "ansible_secrets.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._SECRET_TO_DEPENDENT_ROLES == {"hf_token": ["tts-worker"]}
    # autobot_internal_api_key is deliberately excluded (#11719 — no single
    # clean env-template+restart target across backend/nginx/agent).
    assert "autobot_internal_api_key" not in mod._SECRET_TO_DEPENDENT_ROLES


# ---------------------------------------------------------------------------
# _find_node_ids_for_roles
# ---------------------------------------------------------------------------


def test_find_node_ids_for_roles_matches_only_relevant_nodes():
    db = _fake_db([("node-1", ["tts-worker", "redis"]), ("node-2", ["backend"])])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == ["node-1"]


def test_find_node_ids_for_roles_no_matches():
    db = _fake_db([("node-2", ["backend"])])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == []


def test_find_node_ids_for_roles_handles_null_roles():
    """A node with roles=None (never assigned) must not crash the filter."""
    db = _fake_db([("node-3", None)])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == []


# ---------------------------------------------------------------------------
# GET /secrets/dependent-roles
# ---------------------------------------------------------------------------


def test_get_dependent_roles_mapping_returns_mapping():
    # #13139: the handler declares `response_model=DependentRolesResponse` and
    # returns the model, not a bare dict. The wire shape is what this test is
    # about, so serialise before comparing rather than weakening the assertion
    # to attribute access -- `model_dump()` is exactly what FastAPI encodes.
    result = _run(_secrets_mod.get_dependent_roles_mapping(_FAKE_USER))
    assert result.model_dump() == {"mapping": {"hf_token": ["tts-worker"]}}


# ---------------------------------------------------------------------------
# POST /secrets/apply
# ---------------------------------------------------------------------------


def test_apply_secret_unknown_key_raises_422():
    payload = _secrets_mod.ApplySecretsRequest(key="not_a_real_secret")
    db = _fake_db([])
    with pytest.raises(_secrets_mod.HTTPException) as exc_info:
        _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))
    assert exc_info.value.status_code == 422


def test_apply_secret_no_dependent_nodes_raises_404():
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-2", ["backend"])])  # no node runs tts-worker
    with pytest.raises(_secrets_mod.HTTPException) as exc_info:
        _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))
    assert exc_info.value.status_code == 404


def test_apply_secret_success_runs_playbook_limited_to_matching_nodes():
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-1", ["tts-worker"]), ("node-2", ["backend"])])

    result = _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))

    assert result.success is True
    assert result.key == "hf_token"
    assert result.dependent_roles == ["tts-worker"]
    assert result.target_node_ids == ["node-1"]
    assert len(_FakeExecutor.calls) == 1
    call = _FakeExecutor.calls[0]
    assert call["playbook_name"] == "apply-secrets.yml"
    assert call["limit"] == ["node-1"]
    assert call["extra_vars"] == {"apply_roles_csv": "tts-worker"}


def test_apply_secret_playbook_failure_propagates_success_false():
    _FakeExecutor.result = {"success": False, "output": "boom", "returncode": 1}
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-1", ["tts-worker"])])

    result = _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))

    assert result.success is False
    assert result.output == "boom"
    assert result.returncode == 1


# ---------------------------------------------------------------------------
# #22630: the system-secrets routes write the SLM vault, and consumers resolve on use
# ---------------------------------------------------------------------------

_ADMIN = {"sub": "admin-1"}
_ADMIN_2 = {"sub": "admin-2"}
_KEY = "ollama_token"  # pragma: allowlist secret -- a key NAME


@pytest.fixture()
def vault_routes(monkeypatch):
    """The real vault module over in-memory rows, wired into the loaded routes, with the real resolver."""
    double = _slm_double.install(monkeypatch)
    spec = importlib.util.spec_from_file_location(
        "_system_secrets_vault_under_test", _BACKEND_ROOT / "services" / "system_secrets_vault.py"
    )
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    monkeypatch.setattr(resolver, "_legacy_get", AsyncMock(return_value=None))
    monkeypatch.setattr(_secrets_mod, "slm_vault", double.module)
    monkeypatch.setattr(_secrets_mod, "retrieve_secret", resolver.retrieve_secret)
    monkeypatch.setattr(_secrets_mod, "_legacy_row", AsyncMock(return_value=None))
    monkeypatch.setattr(_secrets_mod, "delete_vault_copy", AsyncMock())
    monkeypatch.setattr(_secrets_mod, "record_backend_copy_tombstone", AsyncMock())  # #23199: its own test file
    monkeypatch.setattr(resolver, "_find_tombstone", AsyncMock(return_value=None))
    monkeypatch.setattr(_secrets_mod, "SECRET_TYPE", "system-secret")
    return double


def test_a_key_set_through_the_create_route_is_in_the_slm_vault_by_name(vault_routes):
    data = _secrets_mod.SecretCreate(key=_KEY, value="first-value-0123")
    response = _run(_secrets_mod.create_secret(data, FakeAsyncSession(), _ADMIN))

    assert response.key == _KEY
    assert vault_routes.names() == [_KEY]
    assert "first-value-0123" not in repr(vault_routes.rows[_KEY].sealed_value)
    assert "first-value-0123" not in response.model_dump_json()


def test_a_rotation_through_the_update_route_is_what_the_consumer_resolves(vault_routes):
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    _run(_secrets_mod.update_secret(_KEY, _secrets_mod.SecretUpdate(value="second-value-4567"), db, _ADMIN_2))

    served = _run(_secrets_mod.get_secret_value(_KEY, db, _ADMIN))

    assert served == {"key": _KEY, "value": "second-value-4567"}  # resolved on use, no restart
    assert vault_routes.names() == [_KEY], "a rotation must not create a second entry"


def test_the_value_route_answers_503_when_the_vault_holds_the_key_but_cannot_open_it(vault_routes, monkeypatch):
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")

    with pytest.raises(_secrets_mod.HTTPException) as refused:
        _run(_secrets_mod.get_secret_value(_KEY, db, _ADMIN))

    assert refused.value.status_code == 503  # never a 200 carrying an older copy


def test_each_route_write_audits_the_key_name_the_actor_and_the_operation_not_the_value(vault_routes):
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    _run(_secrets_mod.update_secret(_KEY, _secrets_mod.SecretUpdate(value="second-value-4567"), db, _ADMIN_2))
    _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))

    events = [(e["resource"], e["actor"], e["operation"]) for e in vault_routes.audit]
    assert events == [(_KEY, "admin-1", "set"), (_KEY, "admin-2", "rotate"), (_KEY, "admin-1", "delete")]
    assert "first-value-0123" not in repr(vault_routes.audit) and "second-value-4567" not in repr(vault_routes.audit)
    assert vault_routes.names() == []


def test_a_write_the_vault_cannot_audit_is_a_503_and_never_a_silent_success(vault_routes):
    from fastapi import HTTPException

    vault_routes.audit_fails = True
    db = FakeAsyncSession()
    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="v-0123456789"), db, _ADMIN))
    assert refused.value.status_code == 503
    assert db.commits == 0 and db.rollbacks >= 1, "nothing half-applied: no commit, and the session is rolled back"


def test_deleting_a_legacy_only_secret_is_audited_with_the_actor_and_the_legacy_store(vault_routes, monkeypatch):
    legacy = SimpleNamespace(id=7, category="system", description=None, created_at=None, updated_at=None)
    lookup = AsyncMock(return_value=legacy)
    monkeypatch.setattr(_secrets_mod, "_legacy_row", lookup)
    db = FakeAsyncSession()
    db.delete = AsyncMock()

    _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))

    assert lookup.await_args_list and all(c.args == (db, _KEY) for c in lookup.await_args_list)
    db.delete.assert_awaited_once_with(legacy)
    assert [(e["resource"], e["actor"], e["operation"], e["store"]) for e in vault_routes.audit] == [
        (_KEY, "admin-1", "delete", "legacy")
    ]


def test_a_secret_in_both_stores_audits_one_delete_not_two(vault_routes, monkeypatch):
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    lookup = AsyncMock(return_value=SimpleNamespace(id=7))
    monkeypatch.setattr(_secrets_mod, "_legacy_row", lookup)
    db.delete = AsyncMock()

    _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))

    assert lookup.await_args_list and all(c.args == (db, _KEY) for c in lookup.await_args_list)
    assert [e["operation"] for e in vault_routes.audit] == ["set", "delete"]


def test_a_system_secret_delete_whose_earlier_copy_survives_is_a_rolled_back_503(vault_routes, monkeypatch):
    from fastapi import HTTPException

    drop = AsyncMock(side_effect=_secrets_mod.VaultClientError("earlier copy stays readable"))
    monkeypatch.setattr(_secrets_mod, "delete_vault_copy", drop)
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    db.commit = AsyncMock()
    db.rollback = AsyncMock()

    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))

    drop.assert_awaited_once_with(_KEY)
    assert refused.value.status_code == 503
    assert refused.value.detail == vault_routes.module.EARLIER_COPY_DETAIL
    db.rollback.assert_awaited()
    db.commit.assert_not_awaited()


def test_an_unusable_root_key_is_a_distinct_503_that_names_the_key_and_never_its_value(vault_routes, monkeypatch):
    from fastapi import HTTPException

    monkeypatch.delenv(_slm_double.ROOT_KEY_ENV)
    with pytest.raises(HTTPException) as refused:
        _run(
            _secrets_mod.create_secret(
                _secrets_mod.SecretCreate(key=_KEY, value="v-0123456789"), FakeAsyncSession(), _ADMIN
            )
        )
    assert refused.value.status_code == 503
    assert refused.value.detail == vault_routes.module.ROOT_KEY_UNUSABLE_DETAIL and "root key" in refused.value.detail
    assert _slm_double.ROOT_KEY_ENV not in refused.value.detail


# ---------------------------------------------------------------------------
# #22630: an SSO secret edited on the Secrets page is the value SSO resolves.
# Supersedes main's test_secrets_route_sso_vault_order_22630.py and test_sso_secret_key_vault_route_22630.py,
# which guarded the same shadowing on the earlier mechanism (store_from_secret_key, a main-backend vault write).
# ---------------------------------------------------------------------------

_PROVIDER_ID = "7f1c2a9e-5b0d-4c3a-9e11-0a1b2c3d4e5f"
_SSO_KEY = f"sso:provider:{_PROVIDER_ID}:client_secret"  # pragma: allowlist secret -- a key NAME


def _load_sso_secrets():
    """The real ``sso_secrets`` module, loaded by path (vault imports bound to the installed double)."""
    spec = importlib.util.spec_from_file_location(
        "_sso_secrets_under_test", _BACKEND_ROOT / "user_management" / "services" / "sso_secrets.py"
    )
    module = importlib.util.module_from_spec(spec)
    with _slm_double.import_seams():  # the installed vault stays; the package-attribute imports resolve
        spec.loader.exec_module(module)
    return module


def test_a_secrets_page_write_of_an_sso_key_lands_in_the_slm_vault_under_that_same_name(vault_routes):
    """(a) create and update of ``sso:provider:<id>:<field>`` write the one vault entry of that name."""
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_SSO_KEY, value="first-sso-value-01"), db, _ADMIN))
    assert vault_routes.names() == [_SSO_KEY]

    _run(_secrets_mod.update_secret(_SSO_KEY, _secrets_mod.SecretUpdate(value="edited-sso-value-02"), db, _ADMIN_2))

    assert vault_routes.names() == [_SSO_KEY], "an edit rotates the entry, it adds no second one"


def test_sso_resolves_the_edited_vault_value_and_never_the_stale_legacy_one(vault_routes):
    """(b) ``retrieve_secret`` reads the vault name first, so the edit is not shadowed by an older copy."""
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_SSO_KEY, value="first-sso-value-01"), db, _ADMIN))
    _run(_secrets_mod.update_secret(_SSO_KEY, _secrets_mod.SecretUpdate(value="edited-sso-value-02"), db, _ADMIN_2))
    manager = _load_sso_secrets().SSOSecretsManager(db)
    manager._retrieve_legacy = AsyncMock(return_value="stale-legacy-value")

    value = _run(manager.retrieve_secret(uuid.UUID(_PROVIDER_ID), "client_secret"))

    assert value == "edited-sso-value-02"
    manager._retrieve_legacy.assert_not_awaited()


def test_a_legacy_only_key_deleted_mid_request_is_a_404_not_a_500(vault_routes, monkeypatch):
    """A metadata edit whose legacy row vanished between the route's lookup and the write (#22630 review)."""
    from fastapi import HTTPException

    legacy = SimpleNamespace(id=7, category="system", description=None, created_at=None, updated_at=None)
    lookup = AsyncMock(side_effect=[legacy, None])
    monkeypatch.setattr(_secrets_mod, "_legacy_row", lookup)
    db = FakeAsyncSession()

    with pytest.raises(HTTPException) as gone:
        _run(_secrets_mod.update_secret(_KEY, _secrets_mod.SecretUpdate(description="d"), db, _ADMIN))

    assert [c.args for c in lookup.await_args_list][:2] == [(db, _KEY), (db, _KEY)]  # both lookups name the key
    assert gone.value.status_code == 404 and db.commits == 0


@pytest.mark.parametrize("raised", ["SlmVaultEntryExists", "SlmVaultConflict"])
def test_a_create_that_loses_a_concurrent_race_is_a_409_and_rolled_back(vault_routes, monkeypatch, raised):
    from fastapi import HTTPException

    race = AsyncMock(side_effect=getattr(vault_routes.module, raised)("a concurrent create won"))
    monkeypatch.setattr(vault_routes.module, "set_secret", race)
    db = FakeAsyncSession()

    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="v-0123456789"), db, _ADMIN))

    assert refused.value.status_code == 409 and db.commits == 0 and db.rollbacks >= 1
    assert race.await_args.kwargs["create_only"] is True
    assert refused.value.detail["code"] == "secret_exists"


def test_an_update_that_loses_a_concurrent_race_says_so(vault_routes, monkeypatch):
    from fastapi import HTTPException

    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    race = AsyncMock(side_effect=vault_routes.module.SlmVaultConflict("a concurrent write won"))
    monkeypatch.setattr(vault_routes.module, "set_secret", race)
    db = FakeAsyncSession()

    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod.update_secret(_KEY, _secrets_mod.SecretUpdate(value="other-value-0123"), db, _ADMIN))

    assert refused.value.status_code == 409 and db.commits == 0 and db.rollbacks >= 1
    assert refused.value.detail == {"code": "secret_changed_meanwhile", "message": "Conflict"}


class _Refused(Exception):
    """A real ``ApprovalRefused`` stand-in: the route catches it, so a MagicMock class would never match."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.reason = reason


def _delete_without_credentials(vault_routes, monkeypatch, *, proposal):
    """Delete a key whose main-backend copy could not be looked for; *proposal* is the queue's AsyncMock."""
    monkeypatch.setattr(_secrets_mod, "delete_vault_copy", AsyncMock(return_value=True))
    monkeypatch.setattr(_secrets_mod, "propose_remote_copy_removal", proposal)
    monkeypatch.setattr(_secrets_mod, "ApprovalRefused", _Refused)
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    db.commit = AsyncMock()
    _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))
    return db


def test_a_delete_without_backend_credentials_files_a_removal_proposal_and_audits_the_possible_copy(
    vault_routes, monkeypatch
):
    proposal = AsyncMock(return_value={"approval_id": "a", "status": "pending", "created": True})
    db = _delete_without_credentials(vault_routes, monkeypatch, proposal=proposal)

    proposal.assert_awaited_once_with(_KEY)
    db.commit.assert_awaited()
    assert vault_routes.names() == []
    trail = [e for e in vault_routes.audit if e["operation"] == "remote-copy-possible"]
    assert len(trail) == 1 and trail[0]["resource"] == _KEY and trail[0]["proposal"] == "filed"
    assert "first-value-0123" not in repr(vault_routes.audit)


def test_a_standalone_delete_still_succeeds_when_no_approval_queue_exists_and_the_audit_keeps_the_record(
    vault_routes, monkeypatch
):
    proposal = AsyncMock(side_effect=_Refused(503, "the queue cannot be reached"))
    db = _delete_without_credentials(vault_routes, monkeypatch, proposal=proposal)

    db.commit.assert_awaited()
    assert vault_routes.names() == []
    trail = [e for e in vault_routes.audit if e["operation"] == "remote-copy-possible"]
    assert len(trail) == 1 and trail[0]["proposal"] == "unavailable"


def test_a_delete_that_could_consult_the_backend_files_no_proposal_and_records_no_possible_copy(
    vault_routes, monkeypatch
):
    proposal = AsyncMock()
    monkeypatch.setattr(_secrets_mod, "propose_remote_copy_removal", proposal)
    db = FakeAsyncSession()
    _run(_secrets_mod.create_secret(_secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), db, _ADMIN))
    monkeypatch.setattr(_secrets_mod, "delete_vault_copy", AsyncMock(return_value=False))

    _run(_secrets_mod.delete_secret(_KEY, db, _ADMIN))

    proposal.assert_not_awaited()
    assert [e["operation"] for e in vault_routes.audit] == ["set", "delete"]


def _new_root() -> str:
    import base64
    import os

    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def test_the_abort_route_lifts_a_marked_rotation_audits_it_and_commits(vault_routes):
    new_root = _new_root()
    _run(_slm_double.mark_rotation_unmoved(vault_routes, new_root))
    db = FakeAsyncSession()
    db.commit = AsyncMock()

    result = _run(_secrets_mod.abort_vault_rotation(_secrets_mod.RotationKey(new_root_key=new_root), db, _ADMIN))

    assert result == {"aborted": True}
    db.commit.assert_awaited_once()
    assert [e["operation"] for e in vault_routes.audit] == ["rotation-abort"]
    assert vault_routes.module.ROTATION_MARKER not in vault_routes.rows


def test_the_abort_route_is_a_409_that_names_the_moved_entries_in_the_log_only(vault_routes, caplog):
    from fastapi import HTTPException

    _run(
        _secrets_mod.create_secret(
            _secrets_mod.SecretCreate(key=_KEY, value="first-value-0123"), FakeAsyncSession(), _ADMIN
        )
    )
    new_root = _new_root()
    _run(vault_routes.rotation.rewrap_secret(None, _KEY, new_root, actor="admin"))
    db = FakeAsyncSession()
    db.rollback = AsyncMock()

    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod.abort_vault_rotation(_secrets_mod.RotationKey(new_root_key=new_root), db, _ADMIN))

    assert refused.value.status_code == 409
    assert refused.value.detail == {"code": "rotation_not_abortable", "message": "Conflict"}
    assert _KEY in caplog.text
    db.rollback.assert_awaited()
    assert vault_routes.module.ROTATION_MARKER in vault_routes.rows


def test_a_finish_that_entries_block_names_them_in_the_log_only(vault_routes, caplog):
    from fastapi import HTTPException

    body = _secrets_mod.RotationKey(new_root_key=_new_root())
    step = AsyncMock(side_effect=vault_routes.module.SlmVaultRotationNotFinishable([_KEY]))
    with pytest.raises(HTTPException) as refused:
        _run(_secrets_mod._rotation_step(step, body, FakeAsyncSession(), _ADMIN))

    assert refused.value.detail == {"code": "rotation_not_finishable", "message": "Conflict"}
    assert _KEY in caplog.text


def test_the_abort_route_is_a_404_when_no_rotation_is_marked_and_a_422_for_a_malformed_key(vault_routes):
    from fastapi import HTTPException

    unmarked, bad = (_secrets_mod.RotationKey(new_root_key=key) for key in (_new_root(), "not-32-bytes"))
    with pytest.raises(HTTPException) as none:
        _run(_secrets_mod.abort_vault_rotation(unmarked, FakeAsyncSession(), _ADMIN))
    with pytest.raises(HTTPException) as malformed:
        _run(_secrets_mod.abort_vault_rotation(bad, FakeAsyncSession(), _ADMIN))
    assert none.value.detail == {"code": "no_rotation", "message": "Not found"}
    assert none.value.status_code == 404 and malformed.value.status_code == 422


def test_the_finish_route_removes_the_marker_audits_it_and_commits(vault_routes, monkeypatch):
    new_root = _new_root()
    monkeypatch.setenv(_slm_double.ROOT_KEY_ENV, new_root)  # this process has cut over
    _run(_slm_double.mark_rotation_unmoved(vault_routes, new_root))
    db = FakeAsyncSession()
    db.commit = AsyncMock()

    result = _run(_secrets_mod.finish_vault_rotation(_secrets_mod.RotationKey(new_root_key=new_root), db, _ADMIN))

    assert result == {"finished": True}
    db.commit.assert_awaited_once()
    assert [e["operation"] for e in vault_routes.audit] == ["rotation-finish"]
    assert vault_routes.module.ROTATION_MARKER not in vault_routes.rows


def test_the_finish_route_is_a_404_without_a_rotation_and_a_422_for_a_key_that_is_not_the_marked_one(vault_routes):
    from fastapi import HTTPException

    unmarked = _secrets_mod.RotationKey(new_root_key=_new_root())
    with pytest.raises(HTTPException) as none:
        _run(_secrets_mod.finish_vault_rotation(unmarked, FakeAsyncSession(), _ADMIN))
    _run(_slm_double.mark_rotation_unmoved(vault_routes, _new_root()))
    with pytest.raises(HTTPException) as wrong:
        _run(_secrets_mod.finish_vault_rotation(unmarked, FakeAsyncSession(), _ADMIN))
    assert none.value.status_code == 404 and wrong.value.status_code == 422
    assert vault_routes.module.ROTATION_MARKER in vault_routes.rows
