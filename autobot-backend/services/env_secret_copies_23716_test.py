# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stored copies of environment-supplied secrets are reported by name and removed only once approved (#23716)."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import HTTPException

from api import settings_env_copies as api
from autobot_shared.ssot_config import AutoBotConfig
from config.loader import ENV_VAR_MAPPINGS, ConfigFileUnloadableError
from config.manager import ConfigManager
from models.approval import ApprovalStatus
from services import config_service, env_secret_copies
from services import env_secret_copies_action as action
from services.approval_execution import ActionRefused, set_verified_decider
from services.env_secret_copies import EnvSecretCopy, PartialRemoval, find_copies, remove_copies

_SECRET = "dummy-" + "value-23716-env"  # pragma: allowlist secret
_URL = f"http://user:{_SECRET}@ollama.example.test:11434"
_ENDPOINT = ("backend", "llm", "local", "providers", "ollama", "endpoint")
_YAML = {
    "memory": {"redis": {"password": _SECRET, "host": "h", "username": _SECRET}},
    "prompts": {"a": "b"},
    "custom": [_SECRET, "keep"],
    "guess": {"password": _SECRET},
}
_JSON = {"redis": {"password": _SECRET}, "ui": {"theme": "dark"}}
_IN_YAML = EnvSecretCopy("config.yaml", "memory.redis.password")
_IN_JSON = EnvSecretCopy("settings.json", "redis.password")


@pytest.fixture
def files(tmp_path, monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTOBOT_REDIS_PASSWORD", _SECRET)
    (tmp_path / "config.yaml").write_text(yaml.dump(_YAML), encoding="utf-8")
    (tmp_path / "settings.json").write_text(json.dumps(_JSON), encoding="utf-8")
    built = ConfigManager(config_dir=str(tmp_path))
    built.settings.use_redis_cache = False
    supplied = AutoBotConfig()
    monkeypatch.setattr(env_secret_copies, "get_config", lambda: supplied)
    # the real default config is built from the process-wide settings, read before this test set its environment
    defaults = {"redis": {"password": _SECRET}, "memory": {"redis": {"password": _SECRET}}}
    monkeypatch.setattr(env_secret_copies, "get_default_config", lambda: defaults)
    for module in (env_secret_copies, config_service):
        monkeypatch.setattr(module, "config_manager", built)
    return tmp_path


def _stored(tmp_path) -> tuple:
    return (
        yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8")),
        json.loads((tmp_path / "settings.json").read_text(encoding="utf-8")),
    )


def test_the_check_lists_the_keys_the_environment_fills_and_never_the_value(files):
    found = find_copies()

    assert found == [_IN_YAML, _IN_JSON]
    assert _SECRET not in repr(found)
    assert _stored(files) == (_YAML, _JSON)


def test_the_same_value_elsewhere_is_neither_listed_nor_removed(files):
    elsewhere = EnvSecretCopy("config.yaml", "memory.redis.username")

    assert elsewhere not in find_copies()
    assert remove_copies({elsewhere, EnvSecretCopy("config.yaml", "custom.0")}) == []
    assert _stored(files) == (_YAML, _JSON)


def test_a_guess_stored_under_a_free_key_is_not_answered(files):
    (files / "settings.json").write_text(json.dumps({"mine": {"password": _SECRET}}), encoding="utf-8")

    assert find_copies() == [_IN_YAML]


@pytest.mark.parametrize(
    "stored,listed",
    [
        (_URL, True),
        (_URL.replace("11434", "1"), True),
        (_URL.replace(_SECRET, "another"), False),
        ("http://ollama.example.test", False),
    ],
    ids=["whole-url", "password-in-url", "other-password", "no-password"],
)
def test_a_connection_string_at_a_mapped_path(files, monkeypatch, stored, listed):
    monkeypatch.setenv("AUTOBOT_OLLAMA_ENDPOINT", _URL)
    data: dict = {}
    node = data
    for key in _ENDPOINT[:-1]:
        node = node.setdefault(key, {})
    node[_ENDPOINT[-1]] = stored
    (files / "config.yaml").write_text(yaml.dump(data), encoding="utf-8")

    assert (EnvSecretCopy("config.yaml", ".".join(_ENDPOINT)) in find_copies()) is listed


def test_only_approved_keys_are_removed(files):
    removed = remove_copies({_IN_YAML})

    assert removed == [_IN_YAML]
    held_yaml, held_json = _stored(files)
    assert held_yaml == {**_YAML, "memory": {"redis": {"host": "h", "username": _SECRET}}}
    assert held_json == _JSON


def test_a_key_that_no_longer_matches_is_kept(files):
    changed = {"redis": {"password": "another-dummy"}}  # pragma: allowlist secret
    (files / "settings.json").write_text(json.dumps(changed), encoding="utf-8")

    assert remove_copies({_IN_JSON}) == []
    assert _stored(files)[1] == changed


def test_an_unloadable_second_file_stops_the_removal_before_anything_is_written(files):
    (files / "settings.json").write_text("{", encoding="utf-8")
    before = (files / "config.yaml").read_bytes()

    with pytest.raises(ConfigFileUnloadableError):
        remove_copies({_IN_YAML, _IN_JSON})

    assert (files / "config.yaml").read_bytes() == before


def _fail_the_second_write(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(env_secret_copies, "save_changes", fail)


def test_a_failed_second_write_says_what_was_removed_and_reloads(files, monkeypatch):
    _fail_the_second_write(monkeypatch)
    reload = MagicMock()
    monkeypatch.setattr(env_secret_copies.config_manager, "reload", reload)

    with pytest.raises(PartialRemoval) as partial:
        remove_copies({_IN_YAML, _IN_JSON})

    assert partial.value.removed == [_IN_YAML]
    reload.assert_called_once()


def _approval(copies, status=ApprovalStatus.APPROVED.value):
    context = {"action": action.ACTION, "copies": [{"file": c.file, "key": c.key} for c in copies]}
    return SimpleNamespace(id=uuid.uuid4(), status=status, context=context)


@pytest.fixture
def audit(monkeypatch):
    rows = SimpleNamespace(attempt=AsyncMock(return_value=object()), outcome=AsyncMock())
    monkeypatch.setattr(action, "record_control_attempt", rows.attempt)
    monkeypatch.setattr(action, "record_control_outcome", rows.outcome)
    return rows


async def test_the_approved_action_removes_and_records_by_name(files, audit):
    approval = _approval([_IN_JSON])
    set_verified_decider(approval, uuid.uuid4())
    session = MagicMock(commit=AsyncMock())

    await action.execute_env_secret_copy_removal(approval, session)

    assert _stored(files)[1] == {"redis": {}, "ui": {"theme": "dark"}}
    body = session.add.call_args.args[0].body
    assert "settings.json: redis.password" in body and _SECRET not in body
    assert _SECRET not in repr(audit.attempt.await_args) + repr(audit.outcome.await_args)


async def test_a_partial_removal_is_audited_with_what_is_gone(files, audit, monkeypatch):
    _fail_the_second_write(monkeypatch)
    approval = _approval([_IN_YAML, _IN_JSON])
    set_verified_decider(approval, uuid.uuid4())

    with pytest.raises(PartialRemoval):
        await action.execute_env_secret_copy_removal(approval, MagicMock())

    assert audit.outcome.await_args.args[3]["removed"] == ["config.yaml:memory.redis.password"]


@pytest.mark.parametrize("status", [ApprovalStatus.APPROVED.value, ApprovalStatus.PENDING.value])
async def test_nothing_is_removed_without_a_verified_approval(files, audit, status):
    approval = _approval([_IN_JSON], status)
    if status == ApprovalStatus.PENDING.value:
        set_verified_decider(approval, uuid.uuid4())

    with pytest.raises(ActionRefused):
        await action.execute_env_secret_copy_removal(approval, MagicMock())

    assert _stored(files) == (_YAML, _JSON)
    audit.attempt.assert_not_awaited()


@pytest.fixture
def proposals(monkeypatch):
    """The approval store and audit log stubbed out; ``open`` is the pending proposal, if any."""
    store = SimpleNamespace(open=None, created=[], withdrawn=[])

    class _Service:
        def __init__(self, _session):
            pass

        async def create_approval(self, **kwargs):
            store.created.append(kwargs)
            return SimpleNamespace(id=kwargs["approval_id"], status="pending", context=kwargs["context"])

        async def withdraw(self, approval_id, by):
            store.withdrawn.append(approval_id)
            store.open = None

    async def pending(*_args):
        return store.open

    async def once(_service, _action, _key, _value, create, **_kwargs):
        return store.open or await create(uuid.uuid4())

    monkeypatch.setattr(api, "ApprovalGateService", _Service)
    monkeypatch.setattr(api, "find_pending_proposal", pending)
    monkeypatch.setattr(api, "create_proposal_once", once)
    monkeypatch.setattr(api, "record_cleanup_proposed", AsyncMock())
    return store


@pytest.fixture(autouse=True)
def listed(monkeypatch):
    """The audit row each answer of the list writes."""
    row = AsyncMock(return_value=True)
    monkeypatch.setattr(api, "audit_log", row)
    return row


async def _propose():
    return await api.propose_env_secret_copy_removal(current_user={"user_id": str(uuid.uuid4())}, session=object())


async def test_the_request_creates_a_pending_proposal_and_changes_nothing(files, proposals):
    out = await _propose()

    assert out.status == "pending" and out.action == action.ACTION
    context = proposals.created[0]["context"]
    assert {"file": "settings.json", "key": "redis.password"} in context["copies"]
    assert api.SCOPE_NOTE in proposals.created[0]["description"]
    assert _SECRET not in repr(proposals.created)
    assert _stored(files) == (_YAML, _JSON)


@pytest.mark.parametrize("same", [True, False], ids=["same-copies", "changed-copies"])
async def test_an_open_proposal_is_replaced_only_when_the_copies_changed(files, proposals, same):
    named = [{"file": c.file, "key": c.key} for c in ([_IN_YAML, _IN_JSON] if same else [_IN_YAML])]
    proposals.open = SimpleNamespace(id=uuid.uuid4(), status="pending", context={"copies": named})
    held = proposals.open.id

    out = await _propose()

    assert proposals.withdrawn == ([] if same else [held])
    assert (out.approval_id == str(held)) is same


_ADMIN_USER = {"user_id": str(uuid.uuid4())}


async def test_the_list_says_what_it_does_not_cover_and_records_who_asked(files, listed):
    out = await api.list_env_secret_copies(current_user=_ADMIN_USER)

    assert out.scope == api.SCOPE_NOTE and len(out.copies) == 2
    row = listed.await_args
    assert row.kwargs["user_id"] == _ADMIN_USER["user_id"] and row.kwargs["details"] == {"count": 2}
    assert row.kwargs["durable"] is True and _SECRET not in repr(row)


@pytest.mark.parametrize("failure", [{"return_value": False}, {"side_effect": OSError("down")}], ids=["no", "raises"])
async def test_the_list_is_not_answered_when_it_cannot_be_recorded(files, listed, failure):
    listed.configure_mock(**failure)

    with pytest.raises(HTTPException) as refused:
        await api.list_env_secret_copies(current_user=_ADMIN_USER)

    assert refused.value.status_code == 503


async def test_the_request_is_409_when_nothing_is_duplicated(monkeypatch, listed):
    monkeypatch.setattr(api, "find_copies", lambda: [])

    with pytest.raises(HTTPException) as refused:
        await api.propose_env_secret_copy_removal(current_user=_ADMIN_USER, session=object())

    assert refused.value.status_code == 409
    assert listed.await_args.kwargs["details"] == {"count": 0}


@pytest.mark.parametrize(
    "variable,value",
    [("AUTOBOT_REDIS_PASSWORD", ""), ("AUTOBOT_OLLAMA_ENDPOINT", "http://user:@ollama.example.test")],
    ids=["empty-password", "url-with-empty-password"],
)
def test_an_empty_environment_secret_makes_nothing_a_copy(files, monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    stored = {
        "memory": {"redis": {"password": "kept-dummy"}},  # pragma: allowlist secret
        "backend": {"llm": {"local": {"providers": {"ollama": {"endpoint": "http://ollama.example.test"}}}}},
    }
    empty = {"memory": {"redis": {"password": ""}}}
    for held in (stored, empty):
        (files / "config.yaml").write_text(yaml.dump(held), encoding="utf-8")
        (files / "settings.json").write_text("{}", encoding="utf-8")

        assert find_copies() == []
        assert remove_copies({_IN_YAML, EnvSecretCopy("config.yaml", ".".join(_ENDPOINT))}) == []
        assert yaml.safe_load((files / "config.yaml").read_text(encoding="utf-8")) == held


_OLDER = {"redis": {"password": "older-dummy"}}  # pragma: allowlist secret


def test_a_copy_that_hides_an_older_value_is_neither_listed_nor_removed(files):
    (files / "config.yaml").write_text(yaml.dump(_OLDER), encoding="utf-8")

    assert _IN_JSON not in find_copies()
    assert remove_copies({_IN_JSON}) == []
    assert _stored(files)[1] == _JSON


def test_an_older_value_that_appears_after_the_proposal_stops_the_removal(files):
    (files / "config.yaml").write_text("{}", encoding="utf-8")
    proposed = set(find_copies())
    (files / "config.yaml").write_text(yaml.dump(_OLDER), encoding="utf-8")

    assert _IN_JSON in proposed
    assert remove_copies(proposed) == []
    assert _stored(files) == (_OLDER, _JSON)


def test_a_removal_does_not_reach_a_key_that_shares_a_yaml_alias(files):
    shared = f"memory:\n  redis: &shared\n    password: {_SECRET}\nother: *shared\n"
    (files / "config.yaml").write_text(shared, encoding="utf-8")

    assert remove_copies({_IN_YAML}) == [_IN_YAML]
    assert _stored(files)[0] == {"memory": {"redis": {}}, "other": {"password": _SECRET}}


def test_a_write_that_would_change_an_unapproved_key_is_not_made(files, monkeypatch):
    monkeypatch.setattr(env_secret_copies, "file_with_changes", lambda *_args: {})
    before = (files / "config.yaml").read_bytes()

    with pytest.raises(RuntimeError, match="approved keys"):
        remove_copies({_IN_YAML})

    assert (files / "config.yaml").read_bytes() == before


def test_a_failed_reload_after_a_write_says_what_was_removed(files, monkeypatch):
    monkeypatch.setattr(env_secret_copies.config_manager, "reload", MagicMock(side_effect=ValueError("bad")))

    with pytest.raises(PartialRemoval) as partial:
        remove_copies({_IN_YAML})

    assert partial.value.removed == [_IN_YAML] and partial.value.reason == "reload_failed"


async def test_a_proposal_that_lost_to_other_copies_is_409(files, proposals, monkeypatch):
    winner = SimpleNamespace(id=uuid.uuid4(), status="pending", context={"copies": []})
    monkeypatch.setattr(api, "create_proposal_once", AsyncMock(return_value=winner))

    with pytest.raises(HTTPException) as refused:
        await _propose()

    assert refused.value.status_code == 409
