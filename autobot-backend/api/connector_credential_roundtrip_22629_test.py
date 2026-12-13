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


def config_reads(source: str) -> set[str]:
    """String keys read from a connector's config mapping (``cfg.get("x")``, ``cfg["x"]``, ``.pop``)."""
    keys: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "pop"):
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


@pytest.mark.parametrize("connector_type", ["gitlab", "gitea", "forgejo"])
def test_a_declared_legacy_alias_is_a_credential_whatever_the_vocabulary_says(connector_type):
    from services.connector_credential_scan import credential_matcher_for

    matches = credential_matcher_for(connector_type)
    assert matches("token") and matches("TOKEN") and matches("key")
    assert not matches("gitlab_url")


def test_the_guard_reaches_every_registered_connector_type():
    assert len(_types()) >= 10 and {"jira", "confluence", "external_adapter", "gitlab"} <= set(_types())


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

    async def store(self, connector_id, owner_id, auth_cls, config):
        self.saved.update(config)
        return "new-secret", {}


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
        await cav.apply_credential_update(cfg, request)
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
