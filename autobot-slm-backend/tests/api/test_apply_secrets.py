# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for the apply-secrets propagation path (#11719).

Covers:
- services.ansible_secrets._SECRET_TO_DEPENDENT_ROLES mapping (hf_token -> tts-worker)
- api.secrets._find_node_ids_for_roles: filters Node.roles JSON column in Python
- api.secrets.apply_secret: 422 when the key has no propagation mapping,
  404 when no node hosts a dependent role, success path runs the playbook
  limited to the matching node_ids
- api.secrets.get_dependent_roles_mapping: exposes the mapping to the frontend

Loads api/secrets.py directly via importlib with fine-grained stubs (mirrors
tests/api/test_fleet_health.py's pattern) instead of importing the package
normally: this dev host cannot read /etc/autobot/db-credentials.env, which
config.Settings() reads at import time via the real `api` package init.  Real
fastapi + pydantic are kept so FastAPI's response_model validation (run at
route-decoration time) sees genuine pydantic classes rather than MagicMocks —
models/schemas.py is real-loaded for the same reason.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
from _slm_secrets_route_loader import load_secrets_route

from testkit.fake_async_session import FakeAsyncSession

_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run(coro):
    """Run an async route handler synchronously in tests."""
    # #13113: asyncio.run() — pytest-asyncio owns the loop lifecycle, so a sync test
    # running before any async test on its worker had no current loop for get_event_loop().
    return asyncio.run(coro)


_secrets_mod = load_secrets_route("_secrets_apply_test")  # the shared loader, tests/_secrets_route_loader.py

_FAKE_USER = {"username": "tester", "is_admin": True}


def _fake_db(rows) -> FakeAsyncSession:
    """Stand-in AsyncSession whose every execute(...) answers `.all()` with *rows* (#11719)."""
    return FakeAsyncSession(default_result=list(rows))


class _FakeExecutor:
    """Stand-in PlaybookExecutor recording the call it received (#11719)."""

    calls: list = []
    result: dict = {"success": True, "output": "ok", "returncode": 0}

    async def execute_playbook(self, **kwargs):
        _FakeExecutor.calls.append(kwargs)
        return _FakeExecutor.result


@pytest.fixture(autouse=True)
def _reset_fake_executor():
    """Patch the *live* services.playbook_executor stub for one test, then restore it.

    _run_apply_secrets does `from services.playbook_executor import
    PlaybookExecutor` lazily at call time, so it resolves against whatever is
    in sys.modules at test-run time (the shared conftest.py stub) — not the
    throwaway stand-in used only while loading api/secrets.py (#11719).
    """
    pb_mod = sys.modules["services.playbook_executor"]
    original = getattr(pb_mod, "PlaybookExecutor", None)
    _FakeExecutor.calls = []
    _FakeExecutor.result = {"success": True, "output": "ok", "returncode": 0}
    pb_mod.PlaybookExecutor = _FakeExecutor
    yield
    if original is not None:
        pb_mod.PlaybookExecutor = original


# ---------------------------------------------------------------------------
# _SECRET_TO_DEPENDENT_ROLES mapping (services/ansible_secrets.py)
# ---------------------------------------------------------------------------


def test_secret_to_dependent_roles_maps_hf_token_to_tts_worker():
    spec = importlib.util.spec_from_file_location(
        "ansible_secrets_standalone", _BACKEND_ROOT / "services" / "ansible_secrets.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._SECRET_TO_DEPENDENT_ROLES == {"hf_token": ["tts-worker"]}
    # autobot_internal_api_key is deliberately excluded (#11719 — no single
    # clean env-template+restart target across backend/nginx/agent).
    assert "autobot_internal_api_key" not in mod._SECRET_TO_DEPENDENT_ROLES


# ---------------------------------------------------------------------------
# _find_node_ids_for_roles
# ---------------------------------------------------------------------------


def test_find_node_ids_for_roles_matches_only_relevant_nodes():
    db = _fake_db([("node-1", ["tts-worker", "redis"]), ("node-2", ["backend"])])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == ["node-1"]


def test_find_node_ids_for_roles_no_matches():
    db = _fake_db([("node-2", ["backend"])])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == []


def test_find_node_ids_for_roles_handles_null_roles():
    """A node with roles=None (never assigned) must not crash the filter."""
    db = _fake_db([("node-3", None)])
    result = _run(_secrets_mod._find_node_ids_for_roles(db, ["tts-worker"]))
    assert result == []


# ---------------------------------------------------------------------------
# GET /secrets/dependent-roles
# ---------------------------------------------------------------------------


def test_get_dependent_roles_mapping_returns_mapping():
    # #13139: the handler declares `response_model=DependentRolesResponse` and
    # returns the model, not a bare dict. The wire shape is what this test is
    # about, so serialise before comparing rather than weakening the assertion
    # to attribute access -- `model_dump()` is exactly what FastAPI encodes.
    result = _run(_secrets_mod.get_dependent_roles_mapping(_FAKE_USER))
    assert result.model_dump() == {"mapping": {"hf_token": ["tts-worker"]}}


# ---------------------------------------------------------------------------
# POST /secrets/apply
# ---------------------------------------------------------------------------


def test_apply_secret_unknown_key_raises_422():
    payload = _secrets_mod.ApplySecretsRequest(key="not_a_real_secret")
    db = _fake_db([])
    with pytest.raises(_secrets_mod.HTTPException) as exc_info:
        _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))
    assert exc_info.value.status_code == 422


def test_apply_secret_no_dependent_nodes_raises_404():
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-2", ["backend"])])  # no node runs tts-worker
    with pytest.raises(_secrets_mod.HTTPException) as exc_info:
        _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))
    assert exc_info.value.status_code == 404


def test_apply_secret_success_runs_playbook_limited_to_matching_nodes():
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-1", ["tts-worker"]), ("node-2", ["backend"])])

    result = _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))

    assert result.success is True
    assert result.key == "hf_token"
    assert result.dependent_roles == ["tts-worker"]
    assert result.target_node_ids == ["node-1"]
    assert len(_FakeExecutor.calls) == 1
    call = _FakeExecutor.calls[0]
    assert call["playbook_name"] == "apply-secrets.yml"
    assert call["limit"] == ["node-1"]
    assert call["extra_vars"] == {"apply_roles_csv": "tts-worker"}


def test_apply_secret_playbook_failure_propagates_success_false():
    _FakeExecutor.result = {"success": False, "output": "boom", "returncode": 1}
    payload = _secrets_mod.ApplySecretsRequest(key="hf_token")
    db = _fake_db([("node-1", ["tts-worker"])])

    result = _run(_secrets_mod.apply_secret(payload, db, _FAKE_USER))

    assert result.success is False
    assert result.output == "boom"
    assert result.returncode == 1
