# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pin: shared modules bound to a mock sqlalchemy name are evicted by the real-ORM helper (#23310).

A shared-root module first imported while sqlalchemy was the conftest stub (``email_normalization``,
via ``sso_service``) caches ``func`` as a MagicMock. A mock's ``__module__`` is ``unittest.mock``, so
the older ``__module__.startswith("sqlalchemy")`` check never flagged it and rebuilt importers bound
the stale helper. The synthetic modules below stand in for that helper; each is registered under an
``autobot_shared.*`` name and every ``sys.modules`` entry is restored afterwards.
"""

import sys
import types
from unittest.mock import MagicMock

import pytest

from tests.api import _real_orm_import as helper

_MOCK_NAME = "autobot_shared._synthetic_mock_func_23310"
_REAL_NAME = "autobot_shared._synthetic_real_func_23310"
_PLAIN_NAME = "autobot_shared._synthetic_plain_23310"


@pytest.fixture
def synthetic_shared_modules():
    # Whole-dict snapshot, not testkit StubSet: StubSet installs stubs, this must also undo evictions.
    snapshot = dict(sys.modules)
    stub = MagicMock()  # stands in for the conftest sqlalchemy stub, so the stub-derived check applies
    sys.modules["sqlalchemy"] = stub
    mock_mod = types.ModuleType(_MOCK_NAME)
    mock_mod.func = stub.func
    real_mod = types.ModuleType(_REAL_NAME)
    real_mod.func = helper.REAL_MODULES["sqlalchemy"].func
    plain_mod = types.ModuleType(_PLAIN_NAME)
    plain_mod.value = 1
    plain_mod.event = MagicMock()  # own unrelated mock under a sqlalchemy-exported name: not stub-derived
    for mod in (mock_mod, real_mod, plain_mod):
        sys.modules[mod.__name__] = mod
    try:
        yield mock_mod, real_mod, plain_mod
    finally:
        sys.modules.clear()
        sys.modules.update(snapshot)


def test_holds_mock_flags_only_the_mock_binding(synthetic_shared_modules):
    mock_mod, real_mod, plain_mod = synthetic_shared_modules
    assert helper._holds_mock_of_a_sqlalchemy_name(mock_mod)
    assert not helper._holds_mock_of_a_sqlalchemy_name(real_mod)
    assert not helper._holds_mock_of_a_sqlalchemy_name(plain_mod)


def test_eviction_pass_rebuilds_mock_bound_shared_module_only(synthetic_shared_modules):
    before = dict(sys.modules)
    evicted = helper._evict_built_on_another_sqlalchemy(exclude=(), already={})
    try:
        assert _MOCK_NAME in evicted
        assert _MOCK_NAME not in sys.modules
        assert _REAL_NAME not in evicted and _REAL_NAME in sys.modules
        assert _PLAIN_NAME not in evicted and _PLAIN_NAME in sys.modules
    finally:
        sys.modules.update(evicted)
    assert all(sys.modules[name] is mod for name, mod in evicted.items())
    assert {n: m for n, m in before.items() if n in evicted} == evicted
