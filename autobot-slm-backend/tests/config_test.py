# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SLM config key persistence: a file- or env-sourced JWT secret is never copied into ``.slm_keys``; a generated key is (#19368).

Runs in a SUBPROCESS: the root conftest stubs ``config`` in sys.modules, and the keys are resolved
when ``config`` is imported.
"""

import os
import subprocess
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_ROOT.parent
_SECRET = "mounted-secret-value-for-test"  # pragma: allowlist secret


def _import_config(tmp_path: Path, env: dict) -> dict:
    """Import real config in a clean interpreter; return the persisted-keys file as name -> value."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("SLM_SECRET", "SLM_ENCRYPTION", "SLM_JWT"))}
    base.update(
        PYTHONPATH=os.pathsep.join([str(_REPO_ROOT), str(_BACKEND_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        SLM_DATA_DIR=str(tmp_path / "data"),
        SLM_CONFIG_DIR=str(tmp_path / "config"),
        **env,
    )
    cmd = [sys.executable, "-c", "import config"]
    proc = subprocess.run(cmd, env=base, capture_output=True, text=True, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr[-1500:]
    keys = tmp_path / "data" / ".slm_keys"
    pairs = [ln.partition("=") for ln in keys.read_text(encoding="utf-8").splitlines() if "=" in ln]
    return {k: v for k, _, v in pairs if not k.startswith("#")}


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
