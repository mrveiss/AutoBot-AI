# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SLM config key persistence: a file- or env-sourced secret is never copied into ``.slm_keys`` (#19368).

Runs in a SUBPROCESS: the root conftest stubs ``config`` in sys.modules, and the keys are resolved
when ``config`` is imported.
"""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_ROOT.parent
_SECRET = "mounted-secret-value-for-test"  # pragma: allowlist secret


def _run_config(tmp_path: Path, env: dict, code: str = "import config") -> subprocess.CompletedProcess:
    """Run *code* in a clean interpreter with real config's environment; the caller checks the exit code."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("SLM_SECRET", "SLM_ENCRYPTION", "SLM_JWT"))}
    base.update(
        PYTHONPATH=os.pathsep.join([str(_REPO_ROOT), str(_BACKEND_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        SLM_DATA_DIR=str(tmp_path / "data"),
        SLM_CONFIG_DIR=str(tmp_path / "config"),
        **env,
    )
    return subprocess.run([sys.executable, "-c", code], env=base, capture_output=True, text=True, cwd=tmp_path)


def _read_keys(tmp_path: Path) -> dict:
    keys = tmp_path / "data" / ".slm_keys"
    pairs = [ln.partition("=") for ln in keys.read_text(encoding="utf-8").splitlines() if "=" in ln]
    return {k: v for k, _, v in pairs if not k.startswith("#")}


def _import_config(tmp_path: Path, env: dict) -> dict:
    """Import real config in a clean interpreter; return the persisted-keys file as name -> value."""
    proc = _run_config(tmp_path, env)
    assert proc.returncode == 0, proc.stderr[-1500:]
    return _read_keys(tmp_path)


def _secret_digest(tmp_path: Path, env: dict) -> str:
    """sha256 of the resolved ``settings.secret_key`` (the value itself is never printed)."""
    code = "import config, hashlib; print(hashlib.sha256(config.settings.secret_key.encode()).hexdigest())"
    proc = _run_config(tmp_path, env, code)
    assert proc.returncode == 0, proc.stderr[-1500:]
    return proc.stdout.strip().splitlines()[-1]


def test_file_sourced_secret_is_not_persisted_but_generated_encryption_key_is(tmp_path):
    secret_file = tmp_path / "jwt"
    secret_file.write_text(_SECRET + "\n", encoding="utf-8")
    persisted = _import_config(tmp_path, {"SLM_JWT_SECRET_FILE": str(secret_file)})
    assert "SLM_SECRET_KEY" not in persisted
    assert _SECRET not in persisted.values()
    assert persisted.get("SLM_ENCRYPTION_KEY")


def test_env_sourced_secret_is_not_persisted_but_generated_encryption_key_is(tmp_path):
    persisted = _import_config(tmp_path, {"SLM_SECRET_KEY": _SECRET})
    assert "SLM_SECRET_KEY" not in persisted
    assert persisted.get("SLM_ENCRYPTION_KEY")


def test_control_nothing_configured_persists_both_generated_keys(tmp_path):
    persisted = _import_config(tmp_path, {})
    assert persisted.get("SLM_SECRET_KEY") and persisted.get("SLM_ENCRYPTION_KEY")


def test_missing_secret_file_stops_startup_and_writes_no_keys(tmp_path):
    proc = _run_config(tmp_path, {"SLM_JWT_SECRET_FILE": str(tmp_path / "absent")})
    assert proc.returncode != 0
    assert "SLM_JWT_SECRET_FILE" in proc.stderr
    assert not (tmp_path / "data" / ".slm_keys").exists()


def test_empty_secret_file_stops_startup(tmp_path):
    empty = tmp_path / "jwt"
    empty.write_text("  \n", encoding="utf-8")
    proc = _run_config(tmp_path, {"SLM_JWT_SECRET_FILE": str(empty)})
    assert proc.returncode != 0
    assert "is empty" in proc.stderr


def test_secret_file_wins_over_slm_secret_key_env(tmp_path):
    secret_file = tmp_path / "jwt"
    secret_file.write_text(_SECRET + "\n", encoding="utf-8")
    digest = _secret_digest(tmp_path, {"SLM_JWT_SECRET_FILE": str(secret_file), "SLM_SECRET_KEY": "env-" + _SECRET})
    assert digest == hashlib.sha256(_SECRET.encode()).hexdigest()


def test_empty_secret_file_variable_means_a_generated_key(tmp_path):
    persisted = _import_config(tmp_path, {"SLM_JWT_SECRET_FILE": ""})
    assert len(persisted.get("SLM_SECRET_KEY", "")) >= 48
    assert persisted["SLM_SECRET_KEY"] != _SECRET


def test_keys_file_is_private_and_not_a_symlink_target(tmp_path):
    _import_config(tmp_path, {})
    keys = tmp_path / "data" / ".slm_keys"
    assert keys.stat().st_mode & 0o777 == 0o600
    assert not list((tmp_path / "data").glob(".slm_keys.*.tmp"))


_KEYS_BODY = "SLM_SECRET_KEY=a-secret\nSLM_ENCRYPTION_KEY=an-enc-key\n"  # pragma: allowlist secret


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores mode 000, so the file would stay readable")
def test_unreadable_keys_file_stops_startup_and_is_left_untouched(tmp_path):
    keys = tmp_path / "data" / ".slm_keys"
    keys.parent.mkdir()
    keys.write_text(_KEYS_BODY, encoding="utf-8")
    keys.chmod(0)
    try:
        proc = _run_config(tmp_path, {})
    finally:
        keys.chmod(0o600)
    assert proc.returncode != 0
    assert str(keys) in proc.stderr
    assert "an-enc-key" not in proc.stderr
    assert keys.read_text(encoding="utf-8") == _KEYS_BODY


def test_corrupt_keys_file_stops_startup_and_is_left_untouched(tmp_path):
    keys = tmp_path / "data" / ".slm_keys"
    keys.parent.mkdir()
    keys.write_bytes(b"SLM_SECRET_KEY=x\n\xff\xfe not a key line\n")
    before = keys.read_bytes()
    proc = _run_config(tmp_path, {})
    assert proc.returncode != 0
    assert keys.read_bytes() == before
