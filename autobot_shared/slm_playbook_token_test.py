# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The playbooks' service token: who it is, how long it lives, and what the command prints (#20248)."""

import secrets

import pytest

from autobot_shared import slm_playbook_token as tokens
from autobot_shared.auth.interactive_principal import is_login_token, is_purpose_bound
from autobot_shared.auth.jwt_core import decode_jwt_or_none


@pytest.fixture(autouse=True)
def _no_ambient_secret(monkeypatch, tmp_path):
    # never the checkout's or this host's own env files
    monkeypatch.setattr(tokens, "_SLM_BACKEND_DIR", tmp_path / "slm")
    monkeypatch.setattr(tokens, "SLM_ENV_FILE_CANDIDATES", (".env", str(tmp_path / "db-credentials.env")))
    for name in ("SLM_SECRET_KEY", "SLM_JWT_SECRET_FILE", "SLM_PLAYBOOK_TOKEN_TTL_SECONDS", "SLM_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)


def _secret() -> str:
    return secrets.token_hex(32)


def _secrets_file(tmp_path, **values):
    path = tmp_path / "slm-secrets.env"
    path.write_text("".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8")
    return path


def test_the_token_names_a_service_and_is_not_a_login() -> None:
    secret = _secret()
    claims = tokens.verified_claims(tokens.mint_token(secret), secret)
    assert claims["sub"] == "service:slm-playbook"
    assert claims["exp"] - claims["iat"] <= 301  # a second may tick between the two stamps
    assert is_purpose_bound(claims) and not is_login_token(claims)


def test_a_verifier_of_the_signing_secret_itself_refuses_it() -> None:
    secret = _secret()
    assert decode_jwt_or_none(tokens.mint_token(secret), secret) is None


def test_expired_tampered_and_foreign_tokens_are_refused() -> None:
    secret = _secret()
    good = tokens.mint_token(secret)
    head, body, signature = good.split(".")
    assert tokens.verified_claims(f"{head}.{body}.{signature[::-1]}", secret) is None
    assert tokens.verified_claims(good, _secret()) is None
    assert tokens.verified_claims("not-a-token", secret) is None
    assert tokens.verified_claims(tokens.mint_token(secret, ttl_seconds=-60), secret) is None


def test_the_command_prints_a_token_the_slm_accepts(tmp_path, capsys) -> None:
    secret = _secret()
    assert tokens.main(["--secrets-file", str(_secrets_file(tmp_path, SLM_SECRET_KEY=secret))]) == 0
    assert tokens.verified_claims(capsys.readouterr().out.splitlines()[-1], secret)


def test_the_secret_file_wins_as_it_does_for_the_slm(tmp_path, capsys) -> None:
    mounted, other = _secret(), _secret()
    (tmp_path / "jwt").write_text(mounted, encoding="utf-8")
    env = _secrets_file(tmp_path, SLM_SECRET_KEY=other, SLM_JWT_SECRET_FILE=tmp_path / "jwt")
    assert tokens.main(["--secrets-file", str(env)]) == 0
    assert tokens.verified_claims(capsys.readouterr().out.splitlines()[-1], mounted)


def test_the_key_the_slm_persisted_is_used_when_none_is_configured(tmp_path, capsys) -> None:
    secret = _secret()
    (tmp_path / ".slm_keys").write_text(f"# generated\nSLM_SECRET_KEY={secret}\n", encoding="utf-8")
    env = _secrets_file(tmp_path, SLM_DATA_DIR=tmp_path)
    assert tokens.main(["--secrets-file", str(env)]) == 0
    assert tokens.verified_claims(capsys.readouterr().out.splitlines()[-1], secret)


def test_a_secret_set_only_in_the_slms_env_file_wins_over_a_persisted_key(tmp_path, capsys) -> None:
    configured, stale = _secret(), _secret()
    (tmp_path / "slm" / "data").mkdir(parents=True)
    (tmp_path / "slm" / "data" / ".slm_keys").write_text(f"SLM_SECRET_KEY={stale}\n", encoding="utf-8")
    (tmp_path / "slm" / ".env").write_text(f"SLM_SECRET_KEY={configured}\n", encoding="utf-8")
    assert tokens.main(["--secrets-file", str(_secrets_file(tmp_path))]) == 0
    assert tokens.verified_claims(capsys.readouterr().out.splitlines()[-1], configured)


def test_a_variable_set_but_empty_overrides_the_env_files_as_for_the_slm(tmp_path, monkeypatch) -> None:
    (tmp_path / "slm").mkdir()
    (tmp_path / "slm" / ".env").write_text(f"SLM_SECRET_KEY={_secret()}\n", encoding="utf-8")
    monkeypatch.setenv("SLM_SECRET_KEY", "")
    assert tokens.load_slm_settings(_secrets_file(tmp_path))["SLM_SECRET_KEY"] == ""


def test_an_unset_variable_leaves_the_env_files_value(tmp_path) -> None:
    configured = _secret()
    (tmp_path / "slm").mkdir()
    (tmp_path / "slm" / ".env").write_text(f"SLM_SECRET_KEY={configured}\n", encoding="utf-8")
    assert tokens.load_slm_settings(_secrets_file(tmp_path))["SLM_SECRET_KEY"] == configured


def test_the_secret_is_used_exactly_as_the_slm_uses_it(tmp_path, monkeypatch) -> None:
    secret = f" {_secret()} "
    monkeypatch.setenv("SLM_SECRET_KEY", secret)
    assert tokens.resolve_slm_secret(tokens.load_slm_settings(_secrets_file(tmp_path))) == secret


@pytest.mark.parametrize("blank", (" ", "\t  "))
def test_a_blank_secret_makes_no_token_and_no_other_key_is_taken(tmp_path, blank) -> None:
    (tmp_path / ".slm_keys").write_text(f"SLM_SECRET_KEY={_secret()}\n", encoding="utf-8")
    assert tokens.resolve_slm_secret({"SLM_SECRET_KEY": blank, "SLM_DATA_DIR": str(tmp_path)}) == ""


def test_without_a_secret_the_command_fails_creates_none_and_prints_no_value(tmp_path, capsys) -> None:
    other = _secret()
    env = _secrets_file(tmp_path, UNRELATED=other, SLM_DATA_DIR=tmp_path / "data")
    assert tokens.main(["--secrets-file", str(env)]) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and other not in printed.err
    assert not (tmp_path / "data").exists()


def test_the_lifetime_is_read_with_the_other_slm_settings(tmp_path, capsys) -> None:
    secret = _secret()
    env = _secrets_file(tmp_path, SLM_SECRET_KEY=secret, SLM_PLAYBOOK_TOKEN_TTL_SECONDS=90)
    assert tokens.main(["--secrets-file", str(env)]) == 0
    claims = tokens.verified_claims(capsys.readouterr().out.splitlines()[-1], secret)
    assert 90 <= claims["exp"] - claims["iat"] <= 91
    assert tokens.token_ttl_seconds({"SLM_PLAYBOOK_TOKEN_TTL_SECONDS": "86400"}) == 600
