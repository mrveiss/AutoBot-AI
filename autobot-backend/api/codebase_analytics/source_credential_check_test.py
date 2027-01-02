# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A repository's credential is checked before it is stored on a code source (#24471).

The secrets store is the real one. ``_sign_in`` puts the real ``auth_middleware`` in place of the suite's stand-in,
whose ``check_admin_permission`` admits everyone; only who is signed in is set by the test.
"""

import sys
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from api import secrets as secrets_api
from api.codebase_analytics import source_service
from api.codebase_analytics.endpoints import sources as sources_ep
from api.codebase_analytics.source_models import (
    CodeSource,
    CodeSourceCreateRequest,
    CodeSourceUpdateRequest,
    SourceStatus,
)
from llc.api import sprints
from tests.conftest import load_real_auth_middleware

_ADMIN = {"id": "alice", "user_id": "alice", "role": "admin"}
_MEMBER = {"id": "bob", "user_id": "bob", "role": "user"}
_VALUE = "x" * 12
_ROUTES = ["create_github", "create_local", "update", "attach"]
# name -> who saves, and which stored entry they name
_REFUSALS = {
    "unknown_id": (_ADMIN, "no-such-entry"),
    "other_kind": (_ADMIN, "password-entry"),
    "other_persons": (_MEMBER, "token-entry"),
    "chat_scoped": (_ADMIN, "chat-entry"),
}


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    """A real secrets store in a temporary file."""
    manager = secrets_api.SecretsManager()
    manager._initialized = True
    manager.secrets_file = str(tmp_path / "secrets.json")
    manager.cipher = Fernet(Fernet.generate_key())
    entry = {"owner_id": "alice", "chat_id": None, "encrypted_value": manager._encrypt_value(_VALUE)}
    manager._save_secrets(
        {
            "token-entry": {**entry, "scope": "general", "type": "token"},
            "key-entry": {**entry, "scope": "general", "type": "api_key"},
            "password-entry": {**entry, "scope": "general", "type": "password"},
            "chat-entry": {**entry, "scope": "chat", "type": "token", "chat_id": "c1"},
        }
    )
    monkeypatch.setattr(secrets_api, "get_secrets_manager", lambda: manager)
    return manager


@pytest.fixture
def saved(monkeypatch):
    """Every source any route saves; no clone or indexing runs."""
    records = []

    async def _save(source):
        records.append(source.model_copy())
        return True

    monkeypatch.setattr(source_service, "save_source", _save)
    monkeypatch.setattr(sources_ep, "save_source", _save)
    monkeypatch.setattr(sources_ep, "_do_sync", AsyncMock())
    monkeypatch.setattr(sources_ep, "_trigger_indexing", AsyncMock())
    return records


def _sign_in(monkeypatch, user):
    # These two first: a first import while the real module is in place would stay bound to it in later tests.
    monkeypatch.setattr("services.mcp_admin_access.admin_gate_caller", AsyncMock(return_value=user))
    monkeypatch.setattr("auth_rbac.audit_role_denied", MagicMock())
    real = load_real_auth_middleware()
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    monkeypatch.setattr(real, "get_current_user", AsyncMock(return_value=user))
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))


async def _create(credential_id, tmp_path, source_type):
    repo = "acme/site" if source_type == "github" else str(tmp_path)
    request = CodeSourceCreateRequest(name="p", source_type=source_type, repo=repo, credential_id=credential_id)
    await sources_ep.create_code_source(request, http_request=MagicMock())


async def _update(credential_id, monkeypatch, tmp_path):
    source = CodeSource(id="src-1", name="p", owner_id="alice")
    monkeypatch.setattr(sources_ep, "get_source", AsyncMock(return_value=source))
    request = CodeSourceUpdateRequest(credential_id=credential_id)
    await sources_ep.update_code_source("src-1", request, http_request=MagicMock())


async def _attach(credential_id, monkeypatch, tmp_path):
    monkeypatch.setattr(sprints, "_load_owned_project", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(sprints, "_project_source_summary", AsyncMock(return_value=None))
    monkeypatch.setattr(sprints.ProjectResponse, "model_validate", MagicMock())
    body = sprints.AttachRepoRequest(repo="acme/site", credential_id=credential_id, branch="main")
    user = await sys.modules["auth_middleware"].get_current_user(None)
    await sprints.attach_project_repo(uuid.uuid4(), body, MagicMock(), AsyncMock(), user, MagicMock())


async def _save_through(route, credential_id, monkeypatch, tmp_path):
    if route.startswith("create_"):
        await _create(credential_id, tmp_path, route.removeprefix("create_"))
    else:
        await {"update": _update, "attach": _attach}[route](credential_id, monkeypatch, tmp_path)


async def _refusal(route, case, monkeypatch, tmp_path):
    user, credential_id = _REFUSALS[case]
    _sign_in(monkeypatch, user)
    with pytest.raises(HTTPException) as caught:
        await _save_through(route, credential_id, monkeypatch, tmp_path)
    return caught.value.status_code, caught.value.detail


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize("case", list(_REFUSALS))
async def test_a_credential_that_does_not_pass_is_not_stored(route, case, monkeypatch, tmp_path, saved):
    status, detail = await _refusal(route, case, monkeypatch, tmp_path)

    assert status == 400
    assert detail["code"] == source_service.SOURCE_CREDENTIAL_REFUSED_CODE
    assert saved == []


@pytest.mark.parametrize("route", _ROUTES)
async def test_every_refusal_gives_the_same_answer(route, monkeypatch, tmp_path, saved):
    answers = [await _refusal(route, case, monkeypatch, tmp_path) for case in _REFUSALS]

    assert all(answer == answers[0] for answer in answers)


async def test_the_log_names_the_reason_without_the_id_or_value(monkeypatch, tmp_path, saved):
    log = MagicMock()
    monkeypatch.setattr(source_service, "logger", log)

    await _refusal("create_github", "other_kind", monkeypatch, tmp_path)

    line = str(log.warning.call_args)
    assert "not a token" in line
    assert "password-entry" not in line and _VALUE not in line


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize("user", [_ADMIN, {**_ADMIN, "id": "carol", "user_id": "carol"}], ids=["own", "administrator"])
async def test_a_token_the_caller_may_read_is_stored(route, user, monkeypatch, tmp_path, saved):
    _sign_in(monkeypatch, user)

    await _save_through(route, "token-entry", monkeypatch, tmp_path)

    assert saved[-1].credential_id == "token-entry"


async def test_an_api_key_is_a_credential_a_clone_can_use(monkeypatch, tmp_path, saved):
    _sign_in(monkeypatch, _ADMIN)

    await _save_through("create_github", "key-entry", monkeypatch, tmp_path)

    assert saved[-1].credential_id == "key-entry"


@pytest.mark.parametrize("route", _ROUTES)
async def test_saving_without_a_credential_needs_no_check(route, monkeypatch, tmp_path, saved):
    _sign_in(monkeypatch, _MEMBER)
    lookup = MagicMock()
    monkeypatch.setattr(secrets_api.get_secrets_manager(), "get_secret", lookup)

    await _save_through(route, None, monkeypatch, tmp_path)

    lookup.assert_not_called()


async def test_an_unchanged_credential_does_not_stop_an_edit(monkeypatch, saved):
    _sign_in(monkeypatch, _ADMIN)
    source = CodeSource(id="src-1", name="p", credential_id="password-entry")
    monkeypatch.setattr(sources_ep, "get_source", AsyncMock(return_value=source))
    request = CodeSourceUpdateRequest(name="renamed", credential_id="password-entry")

    await sources_ep.update_code_source("src-1", request, http_request=MagicMock())

    assert (saved[-1].name, saved[-1].credential_id) == ("renamed", "password-entry")


async def test_a_source_stored_earlier_still_syncs(monkeypatch, tmp_path):
    """Sync is unchanged by this check."""
    source = CodeSource(
        name="p", source_type="github", repo="acme/site", credential_id="token-entry", clone_path=str(tmp_path / "c")
    )
    clone = AsyncMock(return_value="")
    monkeypatch.setattr(sources_ep, "save_source", AsyncMock())
    monkeypatch.setattr(sources_ep, "_run_git_clone", clone)
    monkeypatch.setattr(sources_ep, "_trigger_indexing", AsyncMock())

    await sources_ep._do_sync(source)

    assert source.status == SourceStatus.READY
    assert _VALUE in clone.await_args.args[0]
