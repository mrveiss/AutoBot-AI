# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Envelope-crypto core for AutoBot's unified secrets infrastructure.

Task 1 of umbrella #10088. Pure, database-free primitives that every higher
layer (the SecretsService, vault store, migrations) builds on.

Design
------
- **One root key** (``AUTOBOT_SECRETS_ROOT_KEY``) — the single bootstrap
  secret, supplied via env (it cannot live in the store it protects).
- **Per-vault keys (KEK)** — ``derive_vault_key(root, vault_id)`` stretches the
  root with HKDF-SHA256 keyed to the vault id, so each vault (system, a user,
  an LLC company, a node) has a distinct key. Generalizes the per-company HKDF
  already used by ``llc/services/secret.py``.
- **Envelope encryption** — each secret has its own random **data key (DEK)**
  that encrypts the value *once* (AES-256-GCM). The DEK is then **wrapped** by a
  vault KEK and stored beside the ciphertext. Sharing a secret with another
  user/team/LLC-company = wrapping the *same* DEK for that grantee's KEK, so the
  payload is never re-encrypted or copied as plaintext and no KEK ever crosses a
  vault boundary. Revoking a share drops one wrapped DEK; rotating a KEK
  re-wraps the DEKs and leaves payloads untouched.
- **Authenticated binding (AAD)** — both AEAD layers bind the stable
  identifiers of where the ciphertext lives (the secret id, and for a wrapped
  DEK the grantee), plus the format version, as Associated Data. A
  write-capable attacker therefore cannot move a sealed value or a wrapped DEK
  onto a different secret, relabel a grant's grantee, or downgrade the format —
  any such tamper fails authentication (:class:`DecryptionError`). The
  ``grantee`` field is plaintext metadata *and* is authenticated via AAD.

All AEAD is AES-256-GCM (12-byte random nonce), matching ``field_encryption.py``
and ``encryption_service.py``. A DEK encrypts exactly one value once, so its
nonce never repeats. A KEK wraps many DEKs with random 96-bit nonces; the safe
budget is ~2**32 wraps per KEK (NIST SP 800-38D) — far beyond any real
deployment, with KEK rotation (:func:`rewrap_dek`) as the backstop. Any
authentication failure raises :class:`DecryptionError`.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once

logger = get_logger(__name__)

ROOT_KEY_ENV = "AUTOBOT_SECRETS_ROOT_KEY"
PREVIOUS_ROOT_KEY_ENV = "AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS"  # the key a rotation leaves (#20744)

# On-disk crypto format. Persisted in every blob AND authenticated into the AAD
# so a future v2 (different AEAD/KDF) cannot be downgraded onto by a store-write
# attacker. Bump only when the wire format changes.
FORMAT_VERSION = 1

_KEY_LEN = 32  # AES-256
_NONCE_LEN = 12  # AES-GCM standard nonce
_HKDF_INFO_PREFIX = b"autobot-secrets-vault:"
_MAX_VAULT_ID_LEN = 512


class DecryptionError(Exception):
    """Raised when an AEAD open fails — wrong key, wrong grantee, wrong secret, or tampering."""


class UnsupportedFormatError(Exception):
    """Raised when a serialized blob carries a crypto-format version we can't read."""


def _check_version(data: Mapping[str, object]) -> None:
    version = data.get("v")
    if version != FORMAT_VERSION:
        raise UnsupportedFormatError(f"unsupported secrets crypto format v={version!r} (expected {FORMAT_VERSION})")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    stripped = text.rstrip("=")
    return base64.urlsafe_b64decode(stripped + "=" * (-len(stripped) % 4))


def _aad(kind: bytes, *fields: bytes) -> bytes:
    """Unambiguous (length-prefixed) Associated Data, version-bound and domain-separated.

    Length-prefixing each field makes the encoding injective, so no two distinct
    (kind, fields) tuples can ever collide into the same AAD.
    """
    parts = (FORMAT_VERSION.to_bytes(2, "big"), kind, *fields)
    return b"".join(len(p).to_bytes(4, "big") + p for p in parts)


def _value_aad(secret_id: str) -> bytes:
    return _aad(b"secret-value", secret_id.encode("utf-8"))


def _dek_aad(grantee: str, secret_id: str) -> bytes:
    return _aad(b"wrapped-dek", grantee.encode("utf-8"), secret_id.encode("utf-8"))


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


def _seal_bytes(key: bytes, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    """AES-256-GCM encrypt with associated data; return (nonce, ciphertext-with-tag)."""
    nonce = os.urandom(_NONCE_LEN)
    return nonce, _aesgcm(key).encrypt(nonce, plaintext, aad)


def _open_bytes(key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes | None) -> bytes:
    """AES-256-GCM decrypt; raise :class:`DecryptionError` on any failure."""
    from cryptography.exceptions import InvalidTag

    try:
        return _aesgcm(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DecryptionError("AEAD authentication failed (wrong key/grantee/secret or tampered data)") from exc


def load_root_key() -> bytes:
    """Load the 32-byte root key from ``AUTOBOT_SECRETS_ROOT_KEY`` (url-safe base64).

    Raises RuntimeError naming which check failed, and logs that reason once per
    process (#19051): every caller turns the error into a generic "not configured"
    (a 503, a skipped job), so without this line the cause is invisible on a host.
    """
    return _load_key_from_env(ROOT_KEY_ENV, " — the unified secrets root key is required")


def load_previous_root_key() -> bytes:
    """Load the root key being rotated away from, ``AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS`` (#20744).

    Same checks as :func:`load_root_key`. Set only while field-sealed values are re-sealed.
    """
    return _load_key_from_env(PREVIOUS_ROOT_KEY_ENV, " — it names the root key a rotation moves away from")


def _load_key_from_env(env_name: str, missing_hint: str) -> bytes:
    raw = os.environ.get(env_name, "")
    if not raw:
        _root_key_unusable(f"{env_name} is not set{missing_hint}")
    try:
        key = _b64d(raw)
    except (binascii.Error, ValueError) as exc:
        _root_key_unusable(f"{env_name} is not valid url-safe base64", exc)
    if len(key) != _KEY_LEN:
        _root_key_unusable(f"{env_name} must decode to 32 bytes (got {len(key)})")
    return key


def _root_key_unusable(reason: str, cause: Exception | None = None) -> None:
    """Log *reason* (never the key) once per process, then raise it."""
    log_once(logger, logging.ERROR, reason, "System vault unavailable in this process: %s", reason)
    raise RuntimeError(reason) from cause


def _hkdf(root_key: bytes, info: bytes) -> bytes:
    """The one HKDF-SHA256 derivation every key here uses; *info* is its domain label."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=_KEY_LEN, salt=None, info=info).derive(root_key)


def derive_vault_key(root_key: bytes, vault_id: str) -> bytes:
    """Derive a vault's 32-byte KEK from the root key via HKDF-SHA256."""
    if not vault_id:
        raise ValueError("vault_id must be a non-empty string")
    if len(vault_id) > _MAX_VAULT_ID_LEN:
        raise ValueError(f"vault_id exceeds {_MAX_VAULT_ID_LEN} chars")

    # Single variable-length trailing field after a constant prefix → injective.
    return _hkdf(root_key, _HKDF_INFO_PREFIX + vault_id.encode("utf-8"))


@dataclass(frozen=True)
class SealedSecret:
    """A secret value encrypted once under its own DEK (DEK stored separately)."""

    nonce: bytes
    ciphertext: bytes

    def to_dict(self) -> dict[str, str | int]:
        return {"v": FORMAT_VERSION, "nonce": _b64e(self.nonce), "ciphertext": _b64e(self.ciphertext)}

    @classmethod
    def from_dict(cls, data: Mapping[str, str | int]) -> SealedSecret:
        _check_version(data)
        return cls(nonce=_b64d(str(data["nonce"])), ciphertext=_b64d(str(data["ciphertext"])))


@dataclass(frozen=True)
class WrappedDek:
    """A secret's DEK wrapped under one grantee's vault KEK (one per share)."""

    grantee: str
    nonce: bytes
    ciphertext: bytes

    def to_dict(self) -> dict[str, str | int]:
        return {
            "v": FORMAT_VERSION,
            "grantee": self.grantee,
            "nonce": _b64e(self.nonce),
            "ciphertext": _b64e(self.ciphertext),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, str | int]) -> WrappedDek:
        _check_version(data)
        return cls(
            grantee=str(data["grantee"]),
            nonce=_b64d(str(data["nonce"])),
            ciphertext=_b64d(str(data["ciphertext"])),
        )


def seal(plaintext: bytes, *, secret_id: str, dek: bytes | None = None) -> tuple[SealedSecret, bytes]:
    """Encrypt *plaintext* under a fresh (or supplied) DEK, bound to *secret_id*. Returns (SealedSecret, dek)."""
    if dek is None:
        dek = os.urandom(_KEY_LEN)
    nonce, ciphertext = _seal_bytes(dek, plaintext, _value_aad(secret_id))
    return SealedSecret(nonce=nonce, ciphertext=ciphertext), dek


def wrap_dek(dek: bytes, kek: bytes, grantee: str, *, secret_id: str) -> WrappedDek:
    """Wrap *dek* under a vault *kek* for *grantee*, bound to (grantee, secret_id)."""
    nonce, ciphertext = _seal_bytes(kek, dek, _dek_aad(grantee, secret_id))
    return WrappedDek(grantee=grantee, nonce=nonce, ciphertext=ciphertext)


def unwrap_dek(wrapped: WrappedDek, kek: bytes, *, secret_id: str) -> bytes:
    """Recover the DEK from *wrapped* using the grantee's vault *kek*; authenticates (grantee, secret_id)."""
    return _open_bytes(kek, wrapped.nonce, wrapped.ciphertext, _dek_aad(wrapped.grantee, secret_id))


def open_secret(sealed: SealedSecret, wrapped: WrappedDek, kek: bytes, *, secret_id: str) -> bytes:
    """Decrypt *sealed* by unwrapping its DEK from *wrapped* with vault *kek*; both layers bound to *secret_id*."""
    dek = unwrap_dek(wrapped, kek, secret_id=secret_id)
    return _open_bytes(dek, sealed.nonce, sealed.ciphertext, _value_aad(secret_id))


def rewrap_dek(wrapped: WrappedDek, old_kek: bytes, new_kek: bytes, *, secret_id: str) -> WrappedDek:
    """Re-wrap a grant from *old_kek* to *new_kek* (key rotation; payload untouched)."""
    dek = unwrap_dek(wrapped, old_kek, secret_id=secret_id)
    return wrap_dek(dek, new_kek, wrapped.grantee, secret_id=secret_id)


# --- Single-field sealing (#17981) -------------------------------------------
# One value stored in a column or a key, with no DEK or grant of its own. It uses
# the same AEAD and root key as the vault, and binds *context*, a stable
# identifier of where the value is stored, so a sealed value moved to another
# record or field fails to open. ``field_encryption`` is the facade callers use.

FIELD_FORMAT_PREFIX = "fe1."  # "." is outside the base64url alphabet, so a legacy blob never starts with it
#: Its own HKDF label, not a pseudo vault id under the vault-KEK prefix: the field key's
#: domain separation must not depend on how vault ids are parsed (#17981 review).
_FIELD_KEY_INFO = b"autobot-field-encryption:v1"


#: Its own HKDF label for the audit-trail MAC key (#17219): the key is derived, never stored.
_AUDIT_CHAIN_KEY_INFO = b"autobot-audit-chain-mac:v1"


def derive_audit_chain_key(root_key: bytes | None = None) -> bytes:
    """The 32-byte HMAC key of the tamper-evident audit chain, derived from the root key (#17219).

    Raises RuntimeError (from :func:`load_root_key`) when the root key is unusable, so a caller
    that needs the key fails closed instead of writing a row it cannot authenticate.
    """
    return _hkdf(load_root_key() if root_key is None else root_key, _AUDIT_CHAIN_KEY_INFO)


def _field_aad(context: str) -> bytes:
    if not context:
        raise ValueError("context must name where the sealed value is stored")
    return _aad(b"field-value", context.encode("utf-8"))


def _field_key(root_key: bytes | None = None) -> bytes:
    return _hkdf(load_root_key() if root_key is None else root_key, _FIELD_KEY_INFO)


def seal_field(plaintext: bytes, *, context: str, root_key: bytes | None = None) -> str:
    """Seal *plaintext* under the root-derived field key (the loaded root key unless given), bound to *context*."""
    nonce, ciphertext = _seal_bytes(_field_key(root_key), plaintext, _field_aad(context))
    return FIELD_FORMAT_PREFIX + _b64e(nonce + ciphertext)


def open_field(blob: str, *, context: str, root_key: bytes | None = None) -> bytes:
    """Open a :func:`seal_field` blob; :class:`DecryptionError` if it belongs to another *context* or key."""
    if not blob.startswith(FIELD_FORMAT_PREFIX):
        raise UnsupportedFormatError("not a sealed-field blob")
    raw = _b64d(blob[len(FIELD_FORMAT_PREFIX) :])
    if len(raw) < _NONCE_LEN + 16:
        raise DecryptionError("sealed-field blob is too short")
    return _open_bytes(_field_key(root_key), raw[:_NONCE_LEN], raw[_NONCE_LEN:], _field_aad(context))


def open_unbound_legacy(key: bytes, raw: bytes) -> bytes:
    """Read a value sealed before #17981, i.e. ``nonce || ciphertext`` with no AAD.

    Read-only: nothing seals this format any more. A value read this way is
    sealed in the new format the next time the product itself saves it.
    """
    if len(raw) < _NONCE_LEN + 16:
        raise DecryptionError("legacy sealed value is too short")
    return _open_bytes(key, raw[:_NONCE_LEN], raw[_NONCE_LEN:], None)


def des_ecb_encrypt_protocol(key8: bytes, data: bytes) -> bytes:
    """Single-DES ECB encrypt for a wire protocol that mandates it (RFB VNC auth, #22144).

    NOT an AEAD seal and never for data at rest: classic VNC authentication
    (RFC 6143 7.2.2) is a DES-ECB challenge-response, so the primitive is fixed
    by the protocol. It lives here because this module is the one place ciphers
    are imported (#17981). ``key8`` is the 8-byte DES key; ``data`` a multiple of 8 bytes.
    """
    if len(key8) != 8:
        raise ValueError(f"DES key must be 8 bytes, got {len(key8)}")
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES  # noqa: PLC0415
    from cryptography.hazmat.primitives.ciphers import Cipher, modes  # noqa: PLC0415

    encryptor = Cipher(TripleDES(key8 * 3), modes.ECB()).encryptor()  # nosec B305  # protocol-mandated DES-ECB
    return encryptor.update(data) + encryptor.finalize()
