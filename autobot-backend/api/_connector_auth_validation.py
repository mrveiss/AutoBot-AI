# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Connector auth checks and credential writes, split out of the frozen ``api/knowledge_connectors.py`` (#19714).

Write order (#23093): the connector record first, naming its secret id, then the credential store. A failed record
write leaves the store untouched; a failed store write takes the record write back. No stored credential is deleted
to make up for a failure (#17038).
"""

from __future__ import annotations

import copy
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from api import _connector_sync_claim
from api._connector_keys import read_connector_record, record_data, set_record_config, undo_record_write
from autobot_shared.auth import validate_config_against_schema
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from knowledge.connectors.credential_store import get_credential_store
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.connectors.sync_lease import raise_if_sync_lease_lost
from knowledge.schemas.connectors import CreateConnectorRequest
from services.connector_credential_scan import credential_matcher_for, sensitive_fields_for
from services.credential_write import connector_secret_name

logger = get_logger(__name__)

_NOT_SAVED = "The credential could not be stored, so nothing was saved. Save again."
_PENDING = (
    "The connector settings were saved, the credential was not stored, and the change could not be undone. "
    "Edit this connector, enter the credential again and save."
)
_NOT_ACTIVE = (
    "The stored credential of this connector is revoked or expired, so nothing was saved and the credential "
    "was not changed. Remove this connector and add it again."
)
_OLD_COPY_KEPT = (
    "The credential was stored, but the old copy in the connector record could not be removed. "
    "Edit this connector, enter the credential again and save."
)


class CredentialNotActive(Exception):
    """The secret a record names exists but is revoked or expired; it is never overwritten or revived."""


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


def reserved_secret_id(connector_id: str) -> str:
    """The id a connector's first secret gets: known before it is stored, and the same on every retry (#23093)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, connector_secret_name(connector_id)))


@dataclass(frozen=True)
class PendingCredentialWrite:
    """A credential-store write that runs only after the record naming *secret_id* is saved (#23093)."""

    connector_id: str
    secret_id: str
    owner_id: str
    auth_cls: type
    new_creds: dict
    rotates: bool  # the record already named this secret before the change
    final_config: dict  # the record's config once the store holds the credential

    async def apply(self) -> None:
        """Rotate or create. Either falls back to the other: a reserved id may or may not have been stored."""
        store = get_credential_store()
        create = partial(
            store.store, self.connector_id, self.owner_id, self.auth_cls, self.new_creds, secret_id=self.secret_id
        )
        rotate = partial(store.rotate, self.secret_id, self.new_creds, self.owner_id)
        # A record's named secret can be missing (its store write failed); a new one can exist (concurrent edit).
        first, other = (rotate, create) if self.rotates else (create, rotate)
        missing, taken = LookupError, ValueError  # rotate finds no live secret; create finds the id in use
        try:
            await first()
        except missing if self.rotates else taken:
            try:
                await other()
            except taken if self.rotates else missing:
                raise CredentialNotActive() from None  # the id is in use, yet no live secret has it

    def with_credentials(self, cfg: Any) -> Any:
        """A copy of *cfg* holding the not yet stored credential, for the connection test."""
        full = copy.copy(cfg)
        full.config = {**cfg.config, **self.new_creds}
        return full


def plan_new_credential(
    connector_id: str, owner_id: str, auth_cls: Any, config: dict
) -> tuple[dict, PendingCredentialWrite]:
    """(config without the schema's sensitive fields, the pending write) for a connector being created."""
    sensitive = auth_cls.__sensitive_fields__
    safe = {k: v for k, v in config.items() if k not in sensitive}
    creds = {k: v for k, v in config.items() if k in sensitive}
    secret_id = reserved_secret_id(connector_id)
    return safe, PendingCredentialWrite(connector_id, secret_id, owner_id, auth_cls, creds, False, safe)


async def save_with_credential(cfg: Any, pending: PendingCredentialWrite | None, save: Callable) -> None:
    """Save the record, then write the credential; a failed store write takes the record write back (#23093)."""
    if pending is None:
        await save(cfg)
        return
    previous = await read_connector_record(cfg.connector_id)
    # An edit's route already holds the lease. A new connector can be deleted as soon as it is saved.
    async with nullcontext() if previous else _connector_sync_claim.connector_write_lease(cfg.connector_id):
        await save(cfg)
        written = record_data(cfg)
        try:
            raise_if_sync_lease_lost()  # without the lease a delete can run: take the record back
            await pending.apply()
        except Exception as exc:
            raise await _take_back(cfg.connector_id, written, previous, exc) from None
        if cfg.config != pending.final_config:
            await _drop_old_copy(cfg, written, pending.final_config)


async def _take_back(connector_id: str, written: dict, previous: dict | None, exc: Exception) -> HTTPException:
    """Undo the record write after a failed store write; the answer says what is left."""
    logger.error("Credential of connector %s was not stored: %s", connector_id, describe_failure(exc))
    try:
        undone = await undo_record_write(connector_id, written, previous)
    except Exception as undo_exc:
        logger.error("Record of connector %s was not restored: %s", connector_id, describe_failure(undo_exc))
        undone = False
    if not undone:
        return HTTPException(status_code=503, detail=_PENDING)
    if isinstance(exc, CredentialNotActive):
        return HTTPException(status_code=409, detail=_NOT_ACTIVE)
    return HTTPException(status_code=503, detail=_NOT_SAVED)


async def _drop_old_copy(cfg: Any, written: dict, final_config: dict) -> None:
    """Now that the store holds the credential, take the record's clear-text copy out."""
    cfg.config = final_config
    try:
        done = await set_record_config(cfg.connector_id, written, final_config)
    except Exception as exc:
        logger.error("Old credential copy of connector %s was kept: %s", cfg.connector_id, describe_failure(exc))
        done = False
    if not done:
        raise HTTPException(status_code=503, detail=_OLD_COPY_KEPT)


def _plan_update(cfg: Any, auth_cls: Any, new_creds: dict, final_config: dict) -> PendingCredentialWrite:
    """Name the secret on the record (its own, else the reserved one) and describe the write; stores nothing."""
    rotates = bool(cfg.secret_id)
    cfg.secret_id = cfg.secret_id or reserved_secret_id(cfg.connector_id)  # never a second secret per record
    cfg.auth_type = cfg.auth_type or auth_cls.__name__
    owner_id = cfg.owner_id or "system"
    return PendingCredentialWrite(cfg.connector_id, cfg.secret_id, owner_id, auth_cls, new_creds, rotates, final_config)


def _refuse_unregistered_credential(connector_type: str, config: dict, matches: Callable[[Any], bool]) -> None:
    """422 for a non-blank credential-named key, at any depth, on a type that is not registered."""
    if ConnectorRegistry.get_registered_class(connector_type) is None and _nested_credential_key(config, matches):
        raise HTTPException(
            status_code=422,
            detail="This connector type is not available; send the change without credential fields",
        )


async def apply_credential_update(
    cfg: Any, request: Any, check_candidate: Callable[[Any], Awaitable[None]] | None = None
) -> PendingCredentialWrite | None:
    """Split an update's credential fields off the config, for the credential store (#22629). Writes no store.

    A blank or null value means "keep the current credential", at every depth. A new value is validated against
    the auth schema and returned as a pending write (rotate, or create) for :func:`save_with_credential`; until that
    runs, the config keeps any clear-text copy the record already held. Every other stored
    credential-named key, at any depth, is carried into the new config when the request omits or blanks it: the
    served config hides them, so an edit that round-trips it must not delete them. Everything that can refuse
    the update runs here, before anything is written:
    *check_candidate* (the caller's own checks, e.g. the instance-host egress check) sees a copy of the record
    carrying the merged config and may raise. A type that is not registered takes no credential field.
    """
    if request.config is None:
        return None
    matches = credential_matcher_for(cfg.connector_type)
    _refuse_unregistered_credential(cfg.connector_type, request.config, matches)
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
    pending = None
    if new_creds:
        errors = validate_config_against_schema(auth_cls, {**rest, **new_creds})
        if errors:
            raise HTTPException(status_code=422, detail="Auth config invalid: %s" % "; ".join(errors))
        pending = _plan_update(cfg, auth_cls, new_creds, merged)
        merged = _carry_credentials(cfg.config or {}, rest, matches)  # old copies stay until the store holds the new
    request.config = merged
    return pending
