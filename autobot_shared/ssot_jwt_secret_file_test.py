# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``AUTOBOT_JWT_SECRET_FILE`` feeds ``config.misc.jwt_secret``: file wins, a bad file stops startup (#19368)."""

import hashlib

import pytest
from pydantic import Field

from autobot_shared.secret_file import SecretFileError
from autobot_shared.ssot_config import MiscConfig
from autobot_shared.ssot_jwt_secret_file import JwtSecretFileSettings

_VALUE = "file-secret-value-for-test"  # pragma: allowlist secret


class _Probe(JwtSecretFileSettings):
    jwt_secret: str = Field(default="", alias="AUTOBOT_JWT_SECRET")


def test_misc_config_inherits_the_file_field():
    assert issubclass(MiscConfig, JwtSecretFileSettings)
    assert MiscConfig.model_fields["jwt_secret_file"].alias == "AUTOBOT_JWT_SECRET_FILE"


def test_file_wins_over_the_env_secret(tmp_path, monkeypatch):
    f = tmp_path / "jwt"
    f.write_text(_VALUE + "\n", encoding="utf-8")
    monkeypatch.setenv("AUTOBOT_JWT_SECRET", "env-value")
    monkeypatch.setenv("AUTOBOT_JWT_SECRET_FILE", str(f))
    assert _Probe().jwt_secret == _VALUE


def test_without_a_file_the_env_secret_stands(monkeypatch):
    monkeypatch.delenv("AUTOBOT_JWT_SECRET_FILE", raising=False)
    monkeypatch.setenv("AUTOBOT_JWT_SECRET", "env-value")
    assert _Probe().jwt_secret == "env-value"  # pragma: allowlist secret


def test_missing_file_raises_not_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_JWT_SECRET", "env-value")
    monkeypatch.setenv("AUTOBOT_JWT_SECRET_FILE", str(tmp_path / "absent"))
    with pytest.raises(SecretFileError):
        _Probe()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def test_real_misc_config_file_wins_over_the_env_secret(tmp_path, monkeypatch):
    f = tmp_path / "jwt"
    f.write_text(_VALUE + "\n", encoding="utf-8")
    monkeypatch.setenv("AUTOBOT_JWT_SECRET", "env-value-that-differs")  # pragma: allowlist secret
    monkeypatch.setenv("AUTOBOT_JWT_SECRET_FILE", str(f))
    cfg = MiscConfig(_env_file=None)  # no .env: only the monkeypatched environment speaks
    assert _sha(cfg.jwt_secret) == _sha(_VALUE)


def test_real_misc_config_missing_file_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_JWT_SECRET", "env-value")  # pragma: allowlist secret
    monkeypatch.setenv("AUTOBOT_JWT_SECRET_FILE", str(tmp_path / "absent"))
    with pytest.raises(SecretFileError):
        MiscConfig(_env_file=None)
