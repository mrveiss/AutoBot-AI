# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pin: shared modules bound to a stub-rooted mock sqlalchemy name are rebound in place, never rebuilt (#23310).

A shared-root module first imported while sqlalchemy was the conftest stub (``email_normalization``, via
``sso_service``) caches ``func`` as a MagicMock, and rebuilt importers bound the stale helper. Evicting it
instead splits class identity (``last_platform_admin``'s ``LastPlatformAdminError``, #21018), so the helper
rebinds the mock globals in the module's own ``__dict__`` for the swap and restores them on exit. The
synthetic modules below stand in for those two; each is registered under an ``autobot_shared.*`` name.
"""

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _real_orm_import as helper  # noqa: E402

_FUNC_ONLY = "autobot_shared._synthetic_func_only_23310"
_CLASSY = "autobot_shared._synthetic_classy_23310"
_REAL = "autobot_shared._synthetic_real_func_23310"
_PLAIN = "autobot_shared._synthetic_plain_23310"


@pytest.fixture
def synthetic_shared_modules():
    # Whole-dict snapshot, not testkit StubSet: StubSet installs stubs, this must also undo any module swap.
    snapshot = dict(sys.modules)
    stub = MagicMock()  # stands in for the conftest sqlalchemy stub, so the stub-rooted check applies
    sys.modules["sqlalchemy"] = stub
    func_only = types.ModuleType(_FUNC_ONLY)
    func_only.func = stub.func
    classy = types.ModuleType(_CLASSY)
    classy.select = stub.select
    classy.SyntheticError = type("SyntheticError", (Exception,), {"__module__": _CLASSY})
    real = types.ModuleType(_REAL)
    real.func = helper.REAL_MODULES["sqlalchemy"].func
    plain = types.ModuleType(_PLAIN)
    plain.value = 1
    plain.event = MagicMock()  # own unrelated mock under a sqlalchemy-exported name: not stub-rooted
    for mod in (func_only, classy, real, plain):
        sys.modules[mod.__name__] = mod
    try:
        yield func_only, classy, real, plain, stub
    finally:
        sys.modules.clear()
        sys.modules.update(snapshot)


def test_function_only_module_gets_real_func_in_place_and_mock_back_after(synthetic_shared_modules):
    func_only, _, _, _, stub = synthetic_shared_modules
    with helper._stub_names_rebound():
        assert sys.modules[_FUNC_ONLY] is func_only
        assert func_only.func is helper.REAL_MODULES["sqlalchemy"].func
    assert func_only.func is stub.func


def test_class_defining_module_keeps_its_class_identity_while_its_name_is_real(synthetic_shared_modules):
    _, classy, _, _, stub = synthetic_shared_modules
    error_class = classy.SyntheticError
    with helper._stub_names_rebound():
        assert sys.modules[_CLASSY] is classy
        assert classy.SyntheticError is error_class
        assert classy.select is helper.REAL_MODULES["sqlalchemy"].select
    assert classy.SyntheticError is error_class and classy.select is stub.select


def test_modules_without_stub_rooted_mocks_are_untouched(synthetic_shared_modules):
    _, _, real, plain, _ = synthetic_shared_modules
    real_func, own_mock = real.func, plain.event
    with helper._stub_names_rebound():
        assert real.func is real_func
        assert plain.event is own_mock and plain.value == 1
    assert real.func is real_func and plain.event is own_mock


def test_import_with_real_orm_restores_mock_bindings_and_never_evicts(synthetic_shared_modules):
    func_only, classy, _, _, stub = synthetic_shared_modules
    helper.import_modules_with_real_orm(import_names=())
    assert sys.modules[_FUNC_ONLY] is func_only and sys.modules[_CLASSY] is classy
    assert func_only.func is stub.func and classy.select is stub.select
