# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connector create's auth check, split out of the frozen ``api/knowledge_connectors.py`` (#19714)."""

from __future__ import annotations

import copy
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from autobot_shared.auth import validate_config_against_schema
from knowledge.connectors.credential_store import get_credential_store
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.schemas.connectors import CreateConnectorRequest
from services.connector_credential_scan import credential_matcher_for, sensitive_fields_for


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


def _without_credentials(value: Any, matches: Callable[[Any], bool]) -> Any:
    """*value* with every credential-named key dropped at any depth (nested dicts and lists included)."""
    if isinstance(value, dict):
        return {k: _without_credentials(v, matches) for k, v in value.items() if not matches(k)}
    if isinstance(value, list):
        return [_without_credentials(v, matches) for v in value]
    return value


def served_config(cfg: Any) -> dict:
    """The connector's config as the API may serve it: never a credential, even a legacy clear-text copy (#22629).

    The credential lives in the credential store; a record written before that may still hold the value in its
    config, under the schema's field, a legacy alias, nested, or on a type with no schema. All are dropped from
    the response only; the stored record is untouched.
    """
    return _without_credentials(cfg.config or {}, credential_matcher_for(cfg.connector_type))


def _holds_credential(value: Any, matches: Callable[[Any], bool]) -> bool:
    """True when *value* holds a credential-named key at any depth."""
    if isinstance(value, dict):
        return any(matches(k) or _holds_credential(v, matches) for k, v in value.items())
    return isinstance(value, list) and any(_holds_credential(v, matches) for v in value)


def _is_blank(value: Any) -> bool:
    """None, whitespace, or an empty container: "keep the current value", never "erase it". 0 and False are values."""
    if isinstance(value, (dict, list)):
        return not value
    return value is None or (isinstance(value, str) and not value.strip())


def _refuse_reshape() -> HTTPException:
    return HTTPException(
        status_code=422,
        detail=(
            "This config change would drop or move a stored credential; "
            "re-enter it instead of changing the shape of the list or object that holds it"
        ),
    )


def _carry_dict(stored: dict, incoming: dict, matches: Callable[[Any], bool], superseded: frozenset) -> dict:
    out = dict(incoming)
    present = {k.lower(): k for k in out if isinstance(k, str)}
    for key, value in stored.items():
        if not matches(key):
            if key in out:
                out[key] = _carry_credentials(value, out[key], matches)
        elif key.lower() not in superseded:
            have = present.get(key.lower())
            if have is None:
                out[key] = value
            elif _is_blank(out[have]):  # a blank or null credential means "keep", at every depth
                out[have] = value
    return out


def _carry_list(stored: list, incoming: list, matches: Callable[[Any], bool]) -> list:
    """Carry an item's stored credential only onto the SAME item: its credential-free form must be unchanged."""
    out = list(incoming)
    for index, item in enumerate(stored):
        if not _holds_credential(item, matches):
            continue
        if index >= len(incoming) or _without_credentials(item, matches) != _without_credentials(
            incoming[index], matches
        ):
            raise _refuse_reshape()
        out[index] = _carry_credentials(item, incoming[index], matches)
    return out


def _carry_credentials(
    stored: Any, incoming: Any, matches: Callable[[Any], bool], superseded: frozenset = frozenset()
) -> Any:
    """*incoming* plus every credential-named key *stored* holds that it omits or blanks, at any depth (#22629).

    The served config hides those keys, so an edit that round-trips it omits them and the update replaces the
    stored config wholesale. A non-blank value the request carries wins (a type without a credential store);
    *superseded* (lowercased, top level) are the schema fields whose new value goes to the store instead.
    """
    if isinstance(stored, dict) and isinstance(incoming, dict):
        return _carry_dict(stored, incoming, matches, superseded)
    if isinstance(stored, list) and isinstance(incoming, list):
        return _carry_list(stored, incoming, matches)
    if _holds_credential(stored, matches):
        raise _refuse_reshape()
    return incoming


def _wrong_credential_key(key: str, canon: dict) -> HTTPException:
    fields = ", ".join(sorted(canon.values()))
    return HTTPException(
        status_code=422,
        detail="'%s' is not a credential field of this connector; send the credential as: %s" % (key, fields),
    )


def _nested_credential_key(value: Any, matches: Callable[[Any], bool]) -> str | None:
    """The first credential-named key below *value* that carries a non-blank value, if any."""
    children = list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else []
    if isinstance(value, dict):
        for key, child in value.items():
            if matches(key) and not _is_blank(child):
                return key
    for child in children:
        found = _nested_credential_key(child, matches)
        if found is not None:
            return found
    return None


def _split_request(config: dict, matches: Callable[[Any], bool], canon: dict) -> tuple[dict, dict]:
    """(config without credentials, new credentials by canonical schema field), or a 422 naming the key to use.

    A schema field matches in any case; a blank one is dropped ("keep"). A non-blank value under any other
    credential-named key, at any depth (a legacy alias, a vocabulary match), is refused, never silently ignored.
    """
    rest: dict = {}
    new_creds: dict = {}
    for key, value in config.items():
        if isinstance(key, str) and key.lower() in canon:
            if not _is_blank(value):
                new_creds[canon[key.lower()]] = value
        elif matches(key):
            if not _is_blank(value):
                raise _wrong_credential_key(key, canon)
        else:
            rest[key] = value
    nested = _nested_credential_key(rest, matches)
    if nested is not None:
        raise _wrong_credential_key(nested, canon)
    return rest, new_creds


async def _save_credentials(cfg: Any, auth_cls: type, new_creds: dict, owner_id: str) -> None:
    """Rotate the record's stored secret, or create it for a record that has none yet."""
    store = get_credential_store()
    if cfg.secret_id:  # never a second secret that orphans the first, whatever auth_type says
        await store.rotate(cfg.secret_id, new_creds, owner_id)
    else:
        cfg.secret_id, _ = await store.store(cfg.connector_id, owner_id, auth_cls, new_creds)
    cfg.auth_type = cfg.auth_type or auth_cls.__name__


async def apply_credential_update(
    cfg: Any, request: Any, check_candidate: Callable[[Any], Awaitable[None]] | None = None
) -> None:
    """Route the credential fields of an update into the credential store, never into the stored config (#22629).

    A blank or null value means "keep the current credential", at every depth. A new value is validated against
    the auth schema, then rotates the stored secret or, for a record with none yet, creates it. Every other stored
    credential-named key, at any depth, is carried into the new config when the request omits or blanks it: the
    served config hides them, so an edit that round-trips it must not delete them. Everything that can refuse
    the update runs BEFORE the store is touched, so a refused update leaves no rotated or orphaned secret:
    *check_candidate* (the caller's own checks, e.g. the instance-host egress check) sees a copy of the record
    carrying the merged config and may raise.
    """
    if request.config is None:
        return
    matches = credential_matcher_for(cfg.connector_type)
    sensitive = sensitive_fields_for(cfg.connector_type) or frozenset()
    auth_cls = _auth_cls(cfg.connector_type)
    schema_backed = bool(sensitive) and auth_cls is not None
    canon = {name.lower(): name for name in sensitive}
    rest, new_creds = _split_request(request.config, matches, canon) if schema_backed else (dict(request.config), {})
    merged = _carry_credentials(cfg.config or {}, rest, matches, frozenset(k.lower() for k in new_creds))
    if check_candidate is not None:
        candidate = copy.copy(cfg)
        candidate.config = merged
        await check_candidate(candidate)
    if new_creds:
        errors = validate_config_against_schema(auth_cls, {**rest, **new_creds})
        if errors:
            raise HTTPException(status_code=422, detail="Auth config invalid: %s" % "; ".join(errors))
        await _save_credentials(cfg, auth_cls, new_creds, cfg.owner_id or "system")
    request.config = merged
