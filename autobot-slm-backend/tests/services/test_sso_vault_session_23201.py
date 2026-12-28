# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23201 AC3: SSO code never writes the SLM vault through the users-database session.

Every ``slm_vault`` write in the SSO modules passes either ``None`` (the vault opens its own session) or
``vault_db``, the name ``slm_vault.transaction()`` binds. The request's session is the users database: a vault
write through it would commit or roll back with the provider row, which is the stale-rotation defect.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SLM = Path(__file__).resolve().parents[2]
_SSO_MODULES = (
    "user_management/services/sso_rotation.py",
    "user_management/services/sso_secrets.py",
)
_WRITERS = frozenset(
    {
        "set_secret",
        "delete_secret",
        "set_pending",
        "delete_pending",
        "promote_pending",
        "rewrap_secret",
        "update_metadata",
        "abort_rotation",
        "finish_rotation",
    }
)
_VAULT_SESSION = "vault_db"


def _is_vault(receiver: ast.expr) -> bool:
    """``slm_vault`` itself, or ``slm_vault.rotation()`` (where the root-key rotation writers live)."""
    if isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute):
        receiver = receiver.func.value if receiver.func.attr == "rotation" else receiver
    return isinstance(receiver, ast.Name) and receiver.id == "slm_vault"


def _writes_through_another_session(source: str) -> list[str]:
    """Each ``slm_vault`` write through another session, and each by-name import of a writer the matcher cannot see."""
    bad = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "services.slm_vault":
            bad += [f"import {alias.name}:{node.lineno}" for alias in node.names if alias.name in _WRITERS | {"*"}]
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "services":  # an alias hides it from the matcher
            bad += [f"alias {a.asname}:{node.lineno}" for a in node.names if a.name == "slm_vault" and a.asname]
            continue
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        target = node.func
        if not (_is_vault(target.value) and target.attr in _WRITERS):
            continue
        session = node.args[0] if node.args else None
        own = isinstance(session, ast.Constant) and session.value is None
        scoped = isinstance(session, ast.Name) and session.id == _VAULT_SESSION
        if not (own or scoped):
            bad.append(f"{target.attr}:{node.lineno}")
    return bad


@pytest.mark.parametrize("relative", _SSO_MODULES)
def test_no_sso_vault_write_goes_through_the_users_session(relative: str) -> None:
    source = (_SLM / relative).read_text(encoding="utf-8")
    assert "slm_vault." in source, f"{relative} no longer writes the vault: drop it from _SSO_MODULES"
    assert not _writes_through_another_session(source), f"{relative} writes the SLM vault through another session"


@pytest.mark.parametrize(
    ("call", "flagged"),
    [
        ("slm_vault.set_pending(None, 'n', 'v')", False),
        ("slm_vault.set_secret(vault_db, 'n', 'v')", False),
        ("slm_vault.set_pending(session, 'n', 'v')", True),
        ("slm_vault.promote_pending(db, 'n')", True),
        ("slm_vault.delete_pending(session, 'n')", True),
        ("slm_vault.delete_pending(vault_db, 'n')", False),
        ("slm_vault.delete_pending(None, 'n')", False),
        ("from services.slm_vault import delete_pending", True),
        ("slm_vault.rotation().rewrap_secret(session, 'n', 'k')", True),  # the rotation writers, via the accessor
        ("slm_vault.rotation().rewrap_secret(None, 'n', 'k')", False),
        ("other.rotation().rewrap_secret(session, 'n', 'k')", False),  # not the vault's accessor
        ("slm_vault.get_secret(session, 'n')", False),  # a read is not a write
        ("from services.slm_vault import set_pending", True),  # a bare call would escape the attribute matcher
        ("from services.slm_vault import get_secret", False),
        ("from services.slm_vault import *", True),
        ("from services import slm_vault as vault", True),
        ("from services import slm_vault", False),
    ],
)
def test_the_matcher_flags_only_a_write_through_another_session(call: str, flagged: bool) -> None:
    assert bool(_writes_through_another_session(call)) is flagged
