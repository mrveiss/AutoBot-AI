# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""cat/head/tail on a node judge file names with the shared secret classifier (#23659)."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

# Stub heavy dependencies before loading the module under test, as nodes_execution_test.py does.
sys.path.insert(0, str(Path(__file__).parent.parent))
for _name in ("models.database", "services.auth", "services.database", "sqlalchemy", "sqlalchemy.ext.asyncio"):
    sys.modules.setdefault(_name, MagicMock())

_spec = importlib.util.spec_from_file_location(
    "nodes_execution_secret_names", Path(__file__).parent / "nodes_execution.py"
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

_validate_command = _mod._validate_command


@pytest.mark.parametrize(
    "cmd",
    [
        "cat /opt/app/deploy.ppk",
        "head /opt/app/.env.local",
        "tail /srv/app/credentials.json",
        # A credential directory anywhere in the path counts.
        "cat /opt/app/.kube/config",
        "cat /srv/x/.ssh/config",
        # A bare name has no "/" and is judged all the same.
        "cat .env",
        "tail credentials.json",
        "tail -n 100 id_rsa",
        # After "--" a leading dash is part of a file name.
        "cat -- -server.pem",
    ],
)
def test_a_secret_name_is_refused(cmd: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(cmd)
    assert exc_info.value.status_code == 400
    assert "restricted" in exc_info.value.detail


@pytest.mark.parametrize(
    "cmd",
    [
        # Public certificates are not secrets (#23641).
        "cat /opt/certs/server.crt",
        "head /srv/certs/ca.cert",
        "cat server.crt",
        # Numeric option values and ordinary bare words.
        "tail -n 100 /var/log/syslog",
        "head -c 512 notes.txt",
        "tail -n +5 /tmp/result.json",
        "cat /var/log/autobot.log; bash",
    ],
)
def test_an_ordinary_read_is_allowed(cmd: str) -> None:
    assert _validate_command(cmd) in _mod._FILE_READ_EXECUTABLES


@pytest.mark.parametrize("cmd", ["cat /etc/ssl/certs/ca.crt", "cat //etc/shadow", "head //root/notes.txt"])
def test_a_blocked_prefix_stays_blocked(cmd: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(cmd)
    assert "path is restricted" in exc_info.value.detail


@pytest.mark.parametrize("name", ["auth.log", "auth.log.1", "auth.log.2.gz", "auth.log-20261223", "auth/x.log"])
def test_the_auth_log_and_its_rotations_are_refused(name: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(f"cat /var/log/{name}")
    assert "path is restricted" in exc_info.value.detail


@pytest.mark.parametrize("name", ["autobot/x.log", "authentik/x.log", "authentik.log"])
def test_a_log_that_only_starts_like_auth_is_readable(name: str) -> None:
    assert _validate_command(f"cat /var/log/{name}") == "cat"
