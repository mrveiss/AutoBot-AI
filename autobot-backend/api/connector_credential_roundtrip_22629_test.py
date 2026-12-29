# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connector config: a UI round trip loses no stored value, and no read key is silently misclassified (#22629).

``served_config`` hides every credential-named key at any depth and an update replaces the stored config
wholesale, so a GET-then-PUT must carry the hidden keys forward. The guard half pins that each connector's
own config reads are accounted for: a key the shared BROAD vocabulary calls a credential is either a schema
sensitive field or declared in ``__plain_config_fields__``, so a plain setting is never hidden by accident.
"""

from __future__ import annotations

import ast
import copy
import importlib
import inspect
import re
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from api import _connector_auth_validation as cav
from api.knowledge_connectors import _apply_updates
from autobot_shared.secret_redaction import MatchPolicy, is_credential_field
from knowledge.connectors import registry as registry_module
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.registry import ConnectorRegistry
from services.connector_credential_scan import sensitive_fields_for

for _module, _flag in registry_module._FEATURE_GATED_MODULES.values():  # feature-gated types register on import
    importlib.import_module(_module)

_RECEIVER = re.compile(r"^(self\.)?(cfg|config)(\.config)?$")
#: Module-level helpers that read ``<key>`` from the config they are handed: ``helper(config, "key")`` is a read.
_CONFIG_READ_HELPERS = frozenset({"_effective_patterns"})  # file_server (#22442): one read path for both pattern lists


def config_reads(source: str) -> set[str]:
    """String keys read from a connector's config mapping (``cfg.get("x")``, ``cfg["x"]``, ``.pop``)."""
    keys: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _CONFIG_READ_HELPERS:
            args = node.args
            if (
                len(args) > 1
                and _RECEIVER.match(ast.unparse(args[0]))
                and isinstance(args[1], ast.Constant)
                and isinstance(args[1].value, str)
            ):
                keys.add(args[1].value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "pop"):
            receiver, args = ast.unparse(node.func.value), node.args
            if (
                _RECEIVER.match(receiver)
                and args
                and isinstance(args[0], ast.Constant)
                and isinstance(args[0].value, str)
            ):
                keys.add(args[0].value)
        elif isinstance(node, ast.Subscript) and _RECEIVER.match(ast.unparse(node.value)):
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                keys.add(node.slice.value)
    return keys


def undeclared_credential_reads(source: str, accounted: frozenset[str]) -> list[str]:
    """Read keys the BROAD vocabulary calls a credential that are neither schema-sensitive nor declared plain."""
    caught = {k for k in config_reads(source) if is_credential_field(k, MatchPolicy.BROAD)}
    return sorted(caught - {name.lower() for name in accounted} - accounted)


def _connector_modules(klass: type) -> list[Path]:
    """Source files of the classes in *klass*'s MRO that live under ``knowledge.connectors`` (not the base)."""
    return sorted(
        {
            Path(inspect.getsourcefile(c))
            for c in klass.__mro__
            if c.__module__.startswith("knowledge.connectors.")
            and c is not AbstractConnector
            and not c.__module__.endswith(".base")
        }
    )


def _types() -> list[str]:
    return sorted(ConnectorRegistry.registered_types())


def _accounted(connector_type: str) -> frozenset[str]:
    klass = ConnectorRegistry.registered_types()[connector_type]
    return (
        frozenset(n.lower() for n in getattr(klass, "__plain_config_fields__", ()))
        | frozenset(n.lower() for n in getattr(klass, "__legacy_credential_fields__", ()))
        | frozenset(n.lower() for n in sensitive_fields_for(connector_type) or ())
    )


@pytest.mark.parametrize("connector_type", _types())
def test_every_credential_looking_config_read_is_declared(connector_type):
    klass = ConnectorRegistry.registered_types()[connector_type]
    files = _connector_modules(klass)
    assert files, "no connector module was scanned for %s" % connector_type
    for path in files:
        missing = undeclared_credential_reads(path.read_text(encoding="utf-8"), _accounted(connector_type))
        assert missing == [], (
            "%s reads %s, which the shared vocabulary treats as credentials: add them to its auth schema's "
            "__sensitive_fields__ or its __legacy_credential_fields__ if they are, or to __plain_config_fields__ "
            "if they are plain settings" % (path.name, missing)
        )


@pytest.mark.parametrize("connector_type", _types())
def test_no_key_is_declared_both_a_legacy_credential_and_plain(connector_type):
    klass = ConnectorRegistry.registered_types()[connector_type]
    both = {n.lower() for n in klass.__plain_config_fields__} & {n.lower() for n in klass.__legacy_credential_fields__}
    assert both == set(), "%s declares %s as both plain and a legacy credential" % (connector_type, sorted(both))


def test_a_declared_legacy_alias_is_a_credential_even_when_the_vocabulary_misses_it(monkeypatch):
    from knowledge.connectors.gitlab import GitLabConnector
    from services.connector_credential_scan import credential_matcher_for

    alias = "session"  # measured: MatchPolicy.BROAD does not catch it
    assert not is_credential_field(alias, MatchPolicy.BROAD)
    assert not credential_matcher_for("gitlab")(alias)
    monkeypatch.setattr(GitLabConnector, "__legacy_credential_fields__", frozenset({alias}))
    assert credential_matcher_for("gitlab")(alias) and credential_matcher_for("gitlab")(alias.upper())


def test_a_declared_legacy_alias_wins_over_a_plain_declaration(monkeypatch):
    from knowledge.connectors.jira import JiraConnector
    from services.connector_credential_scan import credential_matcher_for

    assert not credential_matcher_for("jira")("project_keys")  # plain
    monkeypatch.setattr(JiraConnector, "__legacy_credential_fields__", frozenset({"project_keys"}))
    assert credential_matcher_for("jira")("project_keys")


@pytest.mark.parametrize("connector_type", ["gitlab", "gitea", "forgejo"])
def test_the_git_connectors_declare_token_as_their_legacy_alias(connector_type):
    klass = ConnectorRegistry.registered_types()[connector_type]
    assert klass.__legacy_credential_fields__ == frozenset({"token"})


#: Reads each connector must be seen making: if the scanner stops reaching them, the guard is blind.
_MUST_SEE = {
    "audio": {"sources", "whisper_model"},  # loaded by the registry, never by test order (#22629)
    "jira": {"project_keys", "password"},
    "confluence": {"space_keys", "password"},
    "external_adapter": {"source_config", "state_key"},
    "gitlab": {"key", "token"},
    "database": {"connection_string"},
    "file_server": {"base_path", "include_patterns", "exclude_patterns"},
}
_MIN_TOTAL_READS = 97  # measured over the registered types when this guard was written


@pytest.mark.parametrize("connector_type", sorted(_MUST_SEE))
def test_the_scanner_sees_the_reads_it_exists_to_check(connector_type):
    klass = ConnectorRegistry.registered_types()[connector_type]
    seen: set[str] = set()
    for path in _connector_modules(klass):
        seen |= config_reads(path.read_text(encoding="utf-8"))
    assert _MUST_SEE[connector_type] <= seen, sorted(_MUST_SEE[connector_type] - seen)


def test_the_scanner_reads_at_least_as_much_as_when_it_was_written():
    total = 0
    for connector_type in _types():
        seen: set[str] = set()
        for path in _connector_modules(ConnectorRegistry.registered_types()[connector_type]):
            seen |= config_reads(path.read_text(encoding="utf-8"))
        total += len(seen)
    assert total >= _MIN_TOTAL_READS, total


def test_the_guard_reaches_every_registered_connector_type():
    assert len(_types()) >= 15 and {"jira", "confluence", "external_adapter", "gitlab"} <= set(_types())


def test_control_a_planted_undeclared_credential_read_fails_the_guard():
    planted = 'class C:\n    def __init__(self, config):\n        cfg = config.config\n        self.t = cfg.get("webhook_token")\n'
    assert undeclared_credential_reads(planted, frozenset()) == ["webhook_token"]
    assert undeclared_credential_reads(planted, frozenset({"webhook_token"})) == []
    assert undeclared_credential_reads(planted.replace("webhook_token", "page_size"), frozenset()) == []


# --------------------------------------------------------------------------------------------------
# Round trip: GET served config -> PUT it back loses nothing
# --------------------------------------------------------------------------------------------------


class _Store:
    def __init__(self):
        self.saved: dict = {}

    async def rotate(self, secret_id, creds, owner_id):
        self.saved.update(creds)

    async def store(self, connector_id, owner_id, auth_cls, config, secret_id=None):
        self.saved.update(config)
        return secret_id, {}


def _leaves(value, path=()):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _leaves(v, path + (i,))
    else:
        yield path, value


def _at(root, path):
    for step in path:
        root = root[step]
    return root


def _stored_config(connector_type: str, with_clear_copies: bool) -> dict:
    """Every key the connector reads, with distinct sample values, plus extra credential-named settings."""
    klass = ConnectorRegistry.registered_types()[connector_type]
    sensitive = {n.lower() for n in sensitive_fields_for(connector_type) or ()}
    reads: set[str] = set()
    for path in _connector_modules(klass):
        reads |= config_reads(path.read_text(encoding="utf-8"))
    config = {
        k: "v-%s-%s" % (connector_type, k) for k in sorted(reads) if with_clear_copies or k.lower() not in sensitive
    }
    config["extra_service_token"] = "extra-%s" % connector_type
    if connector_type == "external_adapter":
        config["source_config"] = {
            "host": "h",
            "password": "nested-pass",  # pragma: allowlist secret
            "webhook_token": "nested-token",  # pragma: allowlist secret
            "opts": [{"api_key": "nested-key", "n": 1}],  # pragma: allowlist secret
        }
    return config


def _record(connector_type: str, config: dict, secret_id):
    return SimpleNamespace(
        connector_id="c1",
        connector_type=connector_type,
        owner_id="u1",
        secret_id=secret_id,
        auth_type=None,
        config=config,
    )


async def _update_and_write(cfg, request) -> None:
    """Plan the update, then run its store write, as the route does after saving the record (#23093)."""
    pending = await cav.apply_credential_update(cfg, request)
    if pending is not None:
        await pending.apply()
        request.config = pending.final_config


def _update(config) -> SimpleNamespace:
    blank = dict.fromkeys(
        ("name", "enabled", "verification_mode", "schedule_cron", "include_patterns", "exclude_patterns")
    )
    return SimpleNamespace(config=config, max_concurrency=None, **blank)


async def _round_trip(connector_type: str, with_clear_copies: bool, edits: dict) -> tuple[dict, dict, _Store]:
    stored = _stored_config(connector_type, with_clear_copies)
    cfg = _record(connector_type, copy.deepcopy(stored), None if with_clear_copies else "s1")
    request = _update({**copy.deepcopy(cav.served_config(cfg)), **edits})
    store = _Store()
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cfg, request)
    _apply_updates(cfg, request)
    return stored, cfg.config, store


@pytest.mark.asyncio
@pytest.mark.parametrize("with_clear_copies", [True, False], ids=["clear-copies-no-secret", "secret-backed"])
@pytest.mark.parametrize("connector_type", _types())
async def test_putting_the_served_config_back_loses_no_stored_value(connector_type, with_clear_copies):
    stored, after, store = await _round_trip(connector_type, with_clear_copies, {})
    for path, value in _leaves(stored):
        assert _at(after, path) == value, "%s: %s was lost by a GET-then-PUT" % (connector_type, path)
    assert store.saved == {}, "a no-edit round trip must not rewrite the credential store"


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_type", [t for t in _types() if sensitive_fields_for(t)])
async def test_editing_a_credential_keeps_every_other_stored_value(connector_type):
    fields = sorted(sensitive_fields_for(connector_type))
    edits = {name: "rotated-%s" % name for name in fields}
    stored, after, store = await _round_trip(connector_type, True, edits)
    assert store.saved == edits
    for path, value in _leaves(stored):
        if len(path) == 1 and str(path[0]).lower() in {n.lower() for n in fields}:
            assert path[0] not in after, "the superseded clear copy of %s must move to the store" % path[0]
        else:
            assert _at(after, path) == value, "%s: %s was lost by an edit" % (connector_type, path)


@pytest.mark.asyncio
async def test_reshaping_a_list_that_holds_a_stored_credential_is_refused_not_lost():
    from fastapi import HTTPException

    cfg = _record("external_adapter", {"source_config": {"opts": [{"api_key": "k"}]}}, None)
    request = _update({"source_config": {"opts": []}})
    with pytest.raises(HTTPException) as err:
        await cav.apply_credential_update(cfg, request)
    assert err.value.status_code == 422


# --------------------------------------------------------------------------------------------------
# Update refusals happen BEFORE the store is touched; nothing is silently ignored (reviewer round)
# --------------------------------------------------------------------------------------------------


async def _apply(connector_type, stored, request_config, secret_id="s1"):
    from fastapi import HTTPException  # noqa: F401  (the tests below expect it)

    cfg = _record(connector_type, copy.deepcopy(stored), secret_id)
    request, store = _update(request_config), _Store()
    with patch.object(cav, "get_credential_store", return_value=store):
        await _update_and_write(cfg, request)
    return cfg, request, store


_OPT_A = {"name": "a", "api_key": "ka"}  # pragma: allowlist secret
_OPT_B = {"name": "b", "api_key": "kb"}  # pragma: allowlist secret
_ADAPTER_LIST = {"source_config": {"opts": [_OPT_A, _OPT_B]}}


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_id", ["s1", None], ids=["rotate", "create"])
async def test_a_refused_update_never_touches_the_credential_store(secret_id):
    from fastapi import HTTPException

    stored = {"username": "u", "list": [{"n": 1, "token": "t"}]}
    cfg = _record("gitlab", {**stored, "key": "old"}, secret_id)
    request, store = _update({"key": "new-key", "list": []}), _Store()
    with patch.object(cav, "get_credential_store", return_value=store):
        with pytest.raises(HTTPException) as err:
            await cav.apply_credential_update(cfg, request)
    assert err.value.status_code == 422 and store.saved == {}
    assert cfg.secret_id == secret_id and cfg.auth_type is None  # no orphaned secret either


@pytest.mark.asyncio
async def test_a_reordered_list_refuses_instead_of_crossing_credentials():
    from fastapi import HTTPException

    reordered = {"source_config": {"opts": [{"name": "b"}, {"name": "a"}]}}
    with pytest.raises(HTTPException) as err:
        await _apply("external_adapter", _ADAPTER_LIST, reordered, None)
    assert err.value.status_code == 422


@pytest.mark.asyncio
async def test_a_replaced_list_item_does_not_inherit_the_old_items_credential():
    from fastapi import HTTPException

    replaced = {"source_config": {"opts": [{"name": "a"}, {"name": "other-endpoint"}]}}
    with pytest.raises(HTTPException):
        await _apply("external_adapter", _ADAPTER_LIST, replaced, None)


@pytest.mark.asyncio
async def test_an_unchanged_or_appended_list_keeps_each_items_own_credential():
    same = {"source_config": {"opts": [{"name": "a"}, {"name": "b"}, {"name": "c"}]}}
    cfg, request, _ = await _apply("external_adapter", _ADAPTER_LIST, same, None)
    opts = request.config["source_config"]["opts"]
    assert [o.get("api_key") for o in opts] == ["ka", "kb", None] and opts[2] == {"name": "c"}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["key", "KEY", "Key"])
async def test_a_schema_field_in_any_case_is_routed_to_its_canonical_name(field):
    stored = {"gitlab_url": "u", "key": "old"}
    cfg, request, store = await _apply("gitlab", stored, {"gitlab_url": "u", field: "new"})
    assert store.saved == {"key": "new"} and field not in request.config and "key" not in request.config


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_type", ["gitlab", "gitea"])
async def test_a_new_value_under_a_legacy_alias_is_refused_naming_the_field_to_use(connector_type):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        await _apply(connector_type, {"gitlab_url": "u"}, {"gitlab_url": "u", "token": "new"})
    assert err.value.status_code == 422 and "'token'" in err.value.detail and "key" in err.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["top", "nested"])
async def test_a_non_blank_value_under_an_unrecognised_credential_name_is_refused(where):
    from fastapi import HTTPException

    body = {"webhook_token": "x"} if where == "top" else {"hooks": [{"webhook_token": "x"}]}
    with pytest.raises(HTTPException) as err:
        await _apply("gitlab", {"gitlab_url": "u"}, {"gitlab_url": "u", **body})
    assert err.value.status_code == 422 and "webhook_token" in err.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", ["", "   ", None])
async def test_a_blank_or_null_credential_keeps_the_stored_one_at_every_depth(blank):
    stored = {
        "extra_service_token": "top-secret-value",
        "source_config": {"password": "nested-pass"},  # pragma: allowlist secret
    }  # pragma: allowlist secret
    sent = {"extra_service_token": blank, "source_config": {"password": blank}}
    cfg, request, _ = await _apply("external_adapter", stored, sent, None)
    assert request.config == stored


@pytest.mark.asyncio
async def test_a_non_blank_nested_credential_on_a_type_without_a_store_is_still_accepted():
    sent = {"source_config": {"password": "rotated-by-hand"}}  # pragma: allowlist secret
    stored = {"source_config": {"password": "old"}}  # pragma: allowlist secret
    cfg, request, _ = await _apply("external_adapter", stored, sent, None)
    assert request.config["source_config"]["password"] == "rotated-by-hand"  # pragma: allowlist secret


# --------------------------------------------------------------------------------------------------
# The instance-host check refuses BEFORE the store is written; empty containers keep; 0/False are values
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_id", ["s1", None], ids=["rotate", "create"])
async def test_a_credential_change_with_a_refused_host_leaves_the_store_and_record_untouched(secret_id):
    from fastapi import HTTPException

    from api import knowledge_connectors as mod
    from knowledge.connectors.models import ConnectorConfig
    from knowledge.schemas.connectors import UpdateConnectorRequest

    stored = {"gitlab_url": "https://gl.example.org"}
    cfg = ConnectorConfig(connector_id="c1", connector_type="gitlab", name="n", config=copy.deepcopy(stored))
    cfg.secret_id, cfg.owner_id = secret_id, "u1"
    request = UpdateConnectorRequest(config={"gitlab_url": "http://127.0.0.1:9", "key": "new-key"})
    store = _Store()

    async def load(_connector_id):
        return cfg

    with (
        patch.object(cav, "get_credential_store", return_value=store),
        patch.object(mod, "_load_connector", load),
        patch("api._connector_sync_claim.connector_write_lease", lambda _connector_id: nullcontext()),
        patch("knowledge.connectors.base.instance_host_egress", return_value=False),
    ):
        with pytest.raises(HTTPException) as err:
            await mod.update_connector("c1", request)
    assert err.value.status_code == 422 and "gitlab_url" in err.value.detail
    assert store.saved == {} and cfg.secret_id == secret_id and cfg.auth_type is None and cfg.config == stored


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [{}, []], ids=["dict", "list"])
async def test_an_empty_container_under_a_credential_name_keeps_the_stored_value(empty):
    stored = {"extra_service_token": "kept-value"}  # pragma: allowlist secret
    cfg, request, _ = await _apply("external_adapter", stored, {"extra_service_token": empty}, None)
    assert request.config == stored


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0, False], ids=["zero", "false"])
async def test_zero_and_false_under_a_credential_name_are_values_not_blanks(value):
    stored = {"extra_service_token": "kept-value"}  # pragma: allowlist secret
    cfg, request, _ = await _apply("external_adapter", stored, {"extra_service_token": value}, None)
    assert request.config == {"extra_service_token": value}


@pytest.mark.asyncio
async def test_the_shape_refusal_message_fits_lists_and_objects():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        await _apply("external_adapter", {"source_config": {"password": "p"}}, {"source_config": "flat"}, None)
    assert "list or object" in err.value.detail and "reshaping its list" not in err.value.detail
