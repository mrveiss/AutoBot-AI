# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connector create's auth check, split out of the frozen ``api/knowledge_connectors.py`` (#19714)."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from autobot_shared.auth import validate_config_against_schema
from knowledge.connectors.credential_store import get_credential_store
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.schemas.connectors import CreateConnectorRequest
from services.connector_credential_scan import credential_names_for, is_credential_name, sensitive_fields_for


def validated_connector_auth(request: CreateConnectorRequest) -> tuple[Any, Any, str | None]:
    """The connector class, its auth schema and that schema's name, after checking the request (#8145)."""
    klass = ConnectorRegistry.get_registered_class(request.connector_type)
    if klass is None:
        raise HTTPException(
            status_code=422,
            detail="connector_type '%s' is not registered" % request.connector_type,
        )
    # Issue #8145: validate config against the connector's declared auth schema.
    # Skip when a secret_id is supplied: the OAuth flow already obtained and
    # stored the credential, so it is intentionally absent from the config.
    auth_cls = klass.auth_schema()
    auth_type: str | None = None
    if auth_cls is not None:
        auth_type = auth_cls.__name__
        if not request.secret_id:
            errors = validate_config_against_schema(auth_cls, request.config)
            if errors:
                raise HTTPException(
                    status_code=422,
                    detail="Auth config invalid for %s: %s" % (auth_type, "; ".join(errors)),
                )
    return klass, auth_cls, auth_type


def _auth_cls(connector_type: str) -> type | None:
    """The connector's declared auth schema, or None (no schema, or the type is not registered)."""
    klass = ConnectorRegistry.get_registered_class(connector_type)
    return klass.auth_schema() if klass else None


def _without_names(value: Any, names: frozenset) -> Any:
    """*value* with every key in *names* dropped at any depth (nested dicts and lists included)."""
    if isinstance(value, dict):
        return {k: _without_names(v, names) for k, v in value.items() if not is_credential_name(k, names)}
    if isinstance(value, list):
        return [_without_names(v, names) for v in value]
    return value


def served_config(cfg: Any) -> dict:
    """The connector's config as the API may serve it: never a credential, even a legacy clear-text copy (#22629).

    The credential lives in the credential store; a record written before that may still hold the value in its
    config, under the schema's field, a legacy alias, nested, or on a type with no schema. All are dropped from
    the response only; the stored record is untouched.
    """
    return _without_names(cfg.config or {}, credential_names_for(cfg.connector_type))


def _held_credentials(cfg: Any) -> dict:
    """The credential values (any known name, top level) the stored record still holds in clear text."""
    names = credential_names_for(cfg.connector_type)
    return {k: v for k, v in (cfg.config or {}).items() if is_credential_name(k, names) and v not in (None, "")}


async def _save_credentials(cfg: Any, auth_cls: type, new_creds: dict, owner_id: str) -> None:
    """Rotate the record's stored secret, or create it for a record that has none yet."""
    store = get_credential_store()
    if cfg.secret_id:  # never a second secret that orphans the first, whatever auth_type says
        await store.rotate(cfg.secret_id, new_creds, owner_id)
    else:
        cfg.secret_id, _ = await store.store(cfg.connector_id, owner_id, auth_cls, new_creds)
    cfg.auth_type = cfg.auth_type or auth_cls.__name__


async def apply_credential_update(cfg: Any, request: Any) -> None:
    """Route the credential fields of an update into the credential store, never into the stored config (#22629).

    A blank (or whitespace-only) value means "keep the current credential". A new value is validated against the
    auth schema, then rotates the stored secret or, for a record with none yet, creates it. A record that still
    holds a clear-text copy and has no secret keeps every held copy, under any alias (the edit must not lose the
    only credential); it is moved only by an approved proposal.
    """
    if request.config is None:
        return
    sensitive = sensitive_fields_for(cfg.connector_type)
    auth_cls = _auth_cls(cfg.connector_type)
    if not sensitive or auth_cls is None:
        return
    names = credential_names_for(cfg.connector_type)
    new_creds = {k: v for k, v in request.config.items() if k in sensitive and str(v or "").strip()}
    rest = {k: v for k, v in request.config.items() if not is_credential_name(k, names)}
    owner_id = cfg.owner_id or "system"
    if new_creds:
        errors = validate_config_against_schema(auth_cls, {**rest, **new_creds})
        if errors:
            raise HTTPException(status_code=422, detail="Auth config invalid: %s" % "; ".join(errors))
        await _save_credentials(cfg, auth_cls, new_creds, owner_id)
    elif not cfg.secret_id:
        rest.update(_held_credentials(cfg))
    request.config = rest
