# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Field sealing is bound to where the value is stored, and fails closed (#17981)."""

import base64
import os

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from autobot_shared.field_encryption import (
    FieldDecryptionError,
    decrypt_field,
    encrypt_field,
    is_legacy_ciphertext,
    open_tagged,
    reseal_field,
    reseal_tagged,
    seal_tagged,
)


@pytest.fixture(autouse=True)
def _root_key(monkeypatch):
    monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.delenv("AUTOBOT_FIELD_ENCRYPTION_KEY", raising=False)


def _legacy_blob(key: bytes, plaintext: bytes) -> str:
    """A value as the pre-#17981 code sealed it: nonce || ciphertext, no AAD."""
    nonce = os.urandom(12)
    return base64.urlsafe_b64encode(nonce + AESGCM(key).encrypt(nonce, plaintext, None)).decode()


def test_a_sealed_value_round_trips_in_its_own_context():
    blob = encrypt_field("s3cret", context="organization:a:external_pm_config")
    assert not is_legacy_ciphertext(blob)
    assert decrypt_field(blob, context="organization:a:external_pm_config") == "s3cret"


def test_a_sealed_value_moved_to_another_record_does_not_open():
    blob = encrypt_field("s3cret", context="organization:a:external_pm_config")
    with pytest.raises(FieldDecryptionError, match="organization:b:external_pm_config"):
        decrypt_field(blob, context="organization:b:external_pm_config")


def test_a_sealed_value_moved_to_another_field_does_not_open():
    blob = encrypt_field("s3cret", context="redis:k1")
    with pytest.raises(FieldDecryptionError):
        decrypt_field(blob, context="redis:k2")


def test_an_empty_context_is_refused_at_seal_time():
    with pytest.raises(ValueError):
        encrypt_field("s3cret", context="")


def test_a_legacy_value_still_reads_while_its_key_is_set(monkeypatch):
    key = os.urandom(32)
    monkeypatch.setenv("AUTOBOT_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(key).decode())
    blob = _legacy_blob(key, b"old")
    assert is_legacy_ciphertext(blob)
    assert decrypt_field(blob, context="redis:k1") == "old"


def test_a_legacy_value_without_its_key_is_an_error_naming_the_field():
    blob = _legacy_blob(os.urandom(32), b"old")
    with pytest.raises(FieldDecryptionError, match="redis:k1.*AUTOBOT_FIELD_ENCRYPTION_KEY"):
        decrypt_field(blob, context="redis:k1")


@pytest.mark.parametrize("stored", ["fe1.AAAA", "fe1.!!!", "not-base64-%%%", ""])
def test_an_unreadable_value_raises_never_returns_empty(stored):
    with pytest.raises(FieldDecryptionError, match="redis:k1"):
        decrypt_field(stored, context="redis:k1")


def test_a_missing_root_key_is_an_error_not_an_empty_value(monkeypatch):
    blob = encrypt_field("s3cret", context="redis:k1")
    monkeypatch.delenv("AUTOBOT_SECRETS_ROOT_KEY")
    with pytest.raises(FieldDecryptionError, match="redis:k1"):
        decrypt_field(blob, context="redis:k1")


def test_tagged_values_pass_plaintext_through_and_seal_the_rest():
    assert open_tagged("plain", context="redis:k1") == "plain"
    tagged = seal_tagged("s3cret", context="redis:k1")
    assert tagged.startswith("enc:fe1.")
    assert open_tagged(tagged, context="redis:k1") == "s3cret"
    with pytest.raises(FieldDecryptionError):
        open_tagged(tagged, context="redis:k2")


def test_the_field_key_is_its_own_domain_not_a_vault_key():
    """#17981 review: separation must not depend on how vault ids parse."""
    from autobot_shared import secrets_envelope as env

    root = env.load_root_key()
    field_key = env._field_key()
    assert field_key != env.derive_vault_key(root, "field-encryption"), "same key as a vault named like it"
    assert field_key != env.derive_vault_key(root, "system"), "same key as a real vault KEK"
    assert len(field_key) == 32
    blob = encrypt_field("s3cret", context="redis:k1")
    assert decrypt_field(blob, context="redis:k1") == "s3cret"


def _rotate(monkeypatch) -> bytes:
    """The root key values were just sealed under; the caller then installs a new one."""
    return base64.urlsafe_b64decode(os.environ["AUTOBOT_SECRETS_ROOT_KEY"])


class TestResealAfterRootKeyRotation:
    """A value sealed under the previous root key is re-sealed under the current one (#20744)."""

    def _seal_then_rotate(self, monkeypatch, context="redis:k"):
        blob = encrypt_field("s3cret", context=context)
        old = _rotate(monkeypatch)
        monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
        return blob, old

    def test_a_rotated_value_is_unreadable_until_resealed_then_reads_back(self, monkeypatch):
        blob, old = self._seal_then_rotate(monkeypatch)
        with pytest.raises(FieldDecryptionError):
            decrypt_field(blob, context="redis:k")
        fresh = reseal_field(blob, context="redis:k", previous_root_key=old)
        assert fresh is not None and fresh != blob
        assert decrypt_field(fresh, context="redis:k") == "s3cret"

    def test_resealing_twice_changes_nothing_the_second_time(self, monkeypatch):
        blob, old = self._seal_then_rotate(monkeypatch)
        fresh = reseal_field(blob, context="redis:k", previous_root_key=old)
        assert reseal_field(fresh, context="redis:k", previous_root_key=old) is None

    def test_a_value_under_neither_key_raises_and_names_only_the_context(self, monkeypatch):
        blob, _old = self._seal_then_rotate(monkeypatch)
        with pytest.raises(FieldDecryptionError, match="redis:k") as caught:
            reseal_field(blob, context="redis:k", previous_root_key=os.urandom(32))
        assert "s3cret" not in str(caught.value)

    def test_a_pre_binding_value_is_left_for_the_product_to_reseal(self, monkeypatch):
        assert reseal_field("bGVnYWN5LWJsb2I", context="redis:k", previous_root_key=os.urandom(32)) is None

    def test_tagged_values_keep_their_tag_and_plaintext_is_skipped(self, monkeypatch):
        stored = seal_tagged("tok", context="redis:k")
        old = _rotate(monkeypatch)
        monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
        fresh = reseal_tagged(stored, context="redis:k", previous_root_key=old)
        assert fresh.startswith("enc:fe1.") and open_tagged(fresh, context="redis:k") == "tok"
        assert reseal_tagged("plain", context="redis:k", previous_root_key=old) is None

    def test_a_malformed_sealed_blob_is_one_named_failure_not_an_escape(self, monkeypatch):
        _blob, old = self._seal_then_rotate(monkeypatch)
        for bad in ("fe1.!!!not-base64!!!", "fe1.", "fe1.AAAA"):
            with pytest.raises(FieldDecryptionError, match="redis:k"):
                reseal_field(bad, context="redis:k", previous_root_key=old)
