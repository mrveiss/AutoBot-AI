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


def _sensitive_names(connector_type: str) -> tuple[type | None, frozenset]:
    """The connector's auth schema and its sensitive field names (empty when it declares none)."""
    klass = ConnectorRegistry.get_registered_class(connector_type)
    auth_cls = klass.auth_schema() if klass else None
    return auth_cls, frozenset(getattr(auth_cls, "__sensitive_fields__", None) or ())


def served_config(cfg: Any) -> dict:
    """The connector's config as the API may serve it: never a credential, even a legacy clear-text copy (#22629).

    The credential lives in the credential store; a record written before that may still hold the value in its
    config. It is dropped from the response only; the stored record is untouched.
    """
    _auth_cls, sensitive = _sensitive_names(cfg.connector_type)
    return {k: v for k, v in (cfg.config or {}).items() if k not in sensitive}


async def apply_credential_update(cfg: Any, request: Any) -> None:
    """Route the credential fields of an update into the credential store, never into the stored config (#22629).

    A blank value means "keep the current credential". A new value rotates the stored secret, or, for a record that
    has none yet, creates it. A record that still holds a clear-text copy and gets no new value keeps that copy
    (the edit must not lose the only credential); it is moved only by an approved proposal.
    """
    if request.config is None:
        return
    auth_cls, sensitive = _sensitive_names(cfg.connector_type)
    if not sensitive:
        return
    new_creds = {k: v for k, v in request.config.items() if k in sensitive and v not in (None, "")}
    rest = {k: v for k, v in request.config.items() if k not in sensitive}
    owner_id = cfg.owner_id or "system"
    if new_creds and cfg.secret_id and cfg.auth_type:
        await get_credential_store().rotate(cfg.secret_id, new_creds, owner_id)
    elif new_creds:
        cfg.secret_id, _ = await get_credential_store().store(cfg.connector_id, owner_id, auth_cls, new_creds)
        cfg.auth_type = auth_cls.__name__
    elif not cfg.secret_id:
        rest.update({k: v for k, v in (cfg.config or {}).items() if k in sensitive})
    request.config = rest
