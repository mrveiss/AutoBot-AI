# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Teardown guarantees of ProbeModuleStubs (#23287): failed ``__enter__`` and ``_PROBES`` restore."""

from __future__ import annotations

import sys
import types

import pytest

from testkit.probe_module_stubs import ProbeModuleStubs

_MARKER = "utils.error_catalog"


@pytest.fixture
def _no_marker_stub():
    """Skip when a real/other ``utils.error_catalog`` is loaded: the stub would not be installed."""
    if _MARKER in sys.modules:
        pytest.skip("utils.error_catalog already loaded; stub install is a no-op")


def test_failed_enter_rolls_back_stubs(_no_marker_stub, monkeypatch):
    """Failure path: schemas load raises -> stubs are gone and the error propagates."""
    monkeypatch.delitem(sys.modules, "api.schemas_workflows", raising=False)
    monkeypatch.setattr(
        "testkit.module_stubs.StubSet.real_load", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    before = set(sys.modules)
    with pytest.raises(RuntimeError):
        ProbeModuleStubs().__enter__()
    assert _MARKER not in sys.modules
    assert set(sys.modules) == before


def test_successful_enter_installs_then_exit_removes(_no_marker_stub):
    """Normal path: stubs are live inside the block and gone after it."""
    with ProbeModuleStubs(schemas_fallback=_boom_free_fallback):
        assert _MARKER in sys.modules
    assert _MARKER not in sys.modules


def _boom_free_fallback() -> types.ModuleType:
    return types.ModuleType("api.schemas_workflows")


@pytest.fixture
def fake_health(monkeypatch):
    """A loaded ``api.system_health`` stand-in owning a ``_PROBES`` registry."""
    mod = types.ModuleType("api.system_health")
    mod.__file__ = __file__
    mod._PROBES = {"existing": object()}
    monkeypatch.setitem(sys.modules, "api.system_health", mod)
    return mod


def test_exit_restores_probe_registrations(fake_health):
    """Failure contrast: a probe registered inside the block does not survive it."""
    keep = fake_health._PROBES["existing"]
    with ProbeModuleStubs(schemas_fallback=_boom_free_fallback):
        fake_health._PROBES["leaked"] = object()
        fake_health._PROBES["existing"] = object()
    assert set(fake_health._PROBES) == {"existing"}
    assert fake_health._PROBES["existing"] is keep


def test_exit_leaves_probes_alone_when_untouched(fake_health):
    """Normal contrast: an untouched registry is identical after the block."""
    snapshot = dict(fake_health._PROBES)
    with ProbeModuleStubs(schemas_fallback=_boom_free_fallback):
        pass
    assert fake_health._PROBES == snapshot


def test_exit_restores_even_when_ownership_scan_raises(fake_health, monkeypatch):
    """try/finally: restore and probe rollback still run if own_imported_since raises."""
    # A real utils.error_catalog loaded by an earlier test makes the stub install a no-op: unload it so the stub is ours.
    monkeypatch.delitem(sys.modules, _MARKER, raising=False)
    stubs = ProbeModuleStubs(schemas_fallback=_boom_free_fallback)
    stubs.__enter__()
    assert _MARKER in sys.modules
    fake_health._PROBES["leaked"] = object()
    monkeypatch.setattr(stubs._stubs, "own_imported_since", lambda *a: (_ for _ in ()).throw(ValueError("scan")))
    with pytest.raises(ValueError):
        stubs.__exit__(None, None, None)
    assert _MARKER not in sys.modules
    assert set(fake_health._PROBES) == {"existing"}
