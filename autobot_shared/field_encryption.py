# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Field-level encryption for single stored credentials: a facade over ``secrets_envelope`` (#17981).

Every value is sealed with the vault's AEAD core under a key derived from
``AUTOBOT_SECRETS_ROOT_KEY``, and bound to *context*: a stable name for where
the value is stored, such as ``organization:<id>:pm_config``. A sealed value
copied to another record or field does not open.

Values written before #17981 carry no binding and were sealed with
``AUTOBOT_FIELD_ENCRYPTION_KEY``. They stay readable while that key is set, and
are sealed in the new format the next time the product itself saves them. No
code re-seals stored credentials on its own (#17038).

Any read failure raises :class:`FieldDecryptionError` naming the context. It
never returns an empty value that a caller could save back over the credential.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from dataclasses import dataclass

from autobot_shared.error_boundaries.types import PassThroughError
from autobot_shared.secrets_envelope import (
    FIELD_FORMAT_PREFIX,
    DecryptionError,
    UnsupportedFormatError,
    open_field,
    open_unbound_legacy,
    seal_field,
)

logger = logging.getLogger(__name__)

_LEGACY_KEY_ENV = "AUTOBOT_FIELD_ENCRYPTION_KEY"


class FieldDecryptionError(PassThroughError):
    """A stored credential could not be read; the message names its context, never its value.

    A ``PassThroughError``, so every route answers it the same way: the app-level handler
    registered by ``initialization.credential_handlers`` returns one 503 shape (#17981).
    """


def _legacy_key(context: str) -> bytes:
    raw = os.environ.get(_LEGACY_KEY_ENV, "")
    if not raw:
        raise FieldDecryptionError(f"{context}: stored in the pre-#17981 format, and {_LEGACY_KEY_ENV} is not set")
    key = base64.urlsafe_b64decode(raw + "==")
    if len(key) != 32:
        raise FieldDecryptionError(f"{context}: {_LEGACY_KEY_ENV} must be 32 bytes (got {len(key)})")
    return key


def storage_context(store: str, location: str) -> str:
    """The *context* for a value kept in *store* at *location*, e.g. ``redis`` and a key name (#17981).

    One spelling for every caller: the seal is bound to this string, so two hand-built copies that
    drifted apart would make each other's values unreadable.
    """
    if not store or not location:
        raise ValueError("a storage context names both the store and the location")
    return f"{store}:{location}"


def encrypt_field(plaintext: str, *, context: str) -> str:
    """Seal *plaintext*, bound to *context*. Raises if the root key is unusable."""
    return seal_field(plaintext.encode("utf-8"), context=context)


def decrypt_field(ciphertext: str, *, context: str) -> str:
    """Open a value sealed for *context*, in either format. Fails closed with :class:`FieldDecryptionError`."""
    try:
        if ciphertext.startswith(FIELD_FORMAT_PREFIX):
            return open_field(ciphertext, context=context).decode("utf-8")
        raw = base64.urlsafe_b64decode(ciphertext + "==")
        return open_unbound_legacy(_legacy_key(context), raw).decode("utf-8")
    except FieldDecryptionError:
        raise
    except (DecryptionError, UnsupportedFormatError, binascii.Error, ValueError, RuntimeError) as exc:
        raise FieldDecryptionError(f"{context}: stored value cannot be decrypted ({type(exc).__name__})") from exc


def reseal_field(ciphertext: str, *, context: str, previous_root_key: bytes) -> str | None:
    """The value re-sealed under the current root key, or None when there is nothing to do (#20744).

    None means the value already opens under the current key (idempotent) or is a pre-#17981 value,
    which the root key never sealed. A value that opens under neither key raises
    :class:`FieldDecryptionError`; the caller keeps the stored value untouched.
    """
    if is_legacy_ciphertext(ciphertext):
        return None
    try:
        open_field(ciphertext, context=context)
        return None
    except (DecryptionError, UnsupportedFormatError, binascii.Error, ValueError):
        pass  # sealed under another key, or malformed: the previous-key open below decides
    try:
        plaintext = open_field(ciphertext, context=context, root_key=previous_root_key)
    except (DecryptionError, UnsupportedFormatError, binascii.Error, ValueError) as exc:
        raise FieldDecryptionError(f"{context}: opens under neither root key ({type(exc).__name__})") from exc
    return seal_field(plaintext, context=context)


def is_legacy_ciphertext(ciphertext: str) -> bool:
    """True for a value sealed before #17981 (no binding); the next save writes the new format."""
    return not ciphertext.startswith(FIELD_FORMAT_PREFIX)


# Sentinel prefix that distinguishes an encrypted value from a plaintext one.
# Allows backward-compatible reads: if a stored value lacks the prefix it was
# written before encryption was enabled and is returned as-is.
_ENCRYPTED_PREFIX = "enc:"


def seal_tagged(plaintext: str, *, context: str) -> str:
    """Seal for a store that also holds plaintext: the result carries the ``enc:`` tag."""
    return _ENCRYPTED_PREFIX + encrypt_field(plaintext, context=context)


def is_plaintext(stored: str) -> bool:
    """True for a value in a tagged store that was written before encryption (no ``enc:`` tag)."""
    return not stored.startswith(_ENCRYPTED_PREFIX)


def open_tagged(stored: str, *, context: str) -> str:
    """Read a value written by :func:`seal_tagged`. An untagged (pre-encryption) value is returned as-is.

    A tagged value that cannot be decrypted raises :class:`FieldDecryptionError`.
    """
    if is_plaintext(stored):
        return stored
    return decrypt_field(stored[len(_ENCRYPTED_PREFIX) :], context=context)


def reseal_tagged(stored: str, *, context: str, previous_root_key: bytes) -> str | None:
    """:func:`reseal_field` for a value written by :func:`seal_tagged`; None for plaintext or no change (#20744)."""
    if is_plaintext(stored):
        return None
    inner = reseal_field(stored[len(_ENCRYPTED_PREFIX) :], context=context, previous_root_key=previous_root_key)
    return None if inner is None else _ENCRYPTED_PREFIX + inner


# Fields within sso_providers.config that hold credentials and must be
# encrypted at rest.
SSO_SENSITIVE_FIELDS: frozenset[str] = frozenset(
    {
        "client_secret",
        "private_key",
        "private_key_pem",
        "bind_password",
        "service_account_key",
    }
)


def _sso_context(provider_id: str, field: str) -> str:
    return f"sso_provider:{provider_id}:{field}"


def encrypt_sso_config(config: dict, *, provider_id: str) -> dict:
    """Return a copy of *config* with all sensitive fields encrypted.

    Non-sensitive fields are copied verbatim. Already-encrypted values
    (prefixed with ``enc:``) are left unchanged so the function is idempotent.
    """
    out = dict(config)
    for field in SSO_SENSITIVE_FIELDS:
        value = out.get(field)
        if value and isinstance(value, str) and not value.startswith(_ENCRYPTED_PREFIX):
            out[field] = seal_tagged(value, context=_sso_context(provider_id, field))
    return out


def decrypt_sso_config(config: dict, *, provider_id: str) -> dict:
    """Return a copy of *config* with all encrypted sensitive fields decrypted.

    Values that do not carry the ``enc:`` prefix are assumed plaintext (written
    before encryption was rolled out) and are returned unchanged.
    """
    out = dict(config)
    for field in SSO_SENSITIVE_FIELDS:
        value = out.get(field)
        if value and isinstance(value, str):
            out[field] = open_tagged(value, context=_sso_context(provider_id, field))
    return out


@dataclass(frozen=True)
class SsoConfigReseal:
    """One provider's config after a re-seal pass; ``resealed`` and ``failed`` hold field names, never values."""

    config: dict
    resealed: tuple[str, ...]
    unchanged: int
    failed: tuple[str, ...]


def reseal_sso_config(config: dict, *, provider_id: str, previous_root_key: bytes) -> SsoConfigReseal:
    """:func:`reseal_tagged` over every sensitive field of *config* (#20744).

    A field that opens under neither key keeps its stored value and is named in ``failed``; the others still
    re-seal. Plaintext, pre-#17981 and already current values are counted ``unchanged``.
    """
    out, resealed, unchanged, failed = dict(config), [], 0, []
    for field in sorted(SSO_SENSITIVE_FIELDS):
        value = out.get(field)
        if not value:
            continue
        if not isinstance(value, str):
            unchanged += 1
            continue
        try:
            fresh = reseal_tagged(value, context=_sso_context(provider_id, field), previous_root_key=previous_root_key)
        except FieldDecryptionError:
            failed.append(field)
            continue
        if fresh is None:
            unchanged += 1
        else:
            out[field] = fresh
            resealed.append(field)
    return SsoConfigReseal(out, tuple(resealed), unchanged, tuple(failed))


def is_sso_config_encrypted(config: dict) -> bool:
    """Return True if at least one sensitive field in *config* is encrypted."""
    for field in SSO_SENSITIVE_FIELDS:
        value = config.get(field)
        if value and isinstance(value, str) and value.startswith(_ENCRYPTED_PREFIX):
            return True
    return False
