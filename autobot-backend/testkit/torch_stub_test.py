# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""install_absent_torch_stubs probes torch once and never imports an installed torch (#23021)."""

import sys
from unittest.mock import MagicMock

import pytest

from testkit import torch_stub

_NAMES = ("torch", "torch.nn", "torch.cuda")


_ABSENT = object()


@pytest.fixture
def torch_names_isolated():
    """Remove every torch name for one test; put back the originals (or drop the new keys) after."""
    names = {*_NAMES, *(k for k in sys.modules if k.startswith("torch."))}
    saved = {name: sys.modules.get(name, _ABSENT) for name in names}
    for name in names:
        sys.modules.pop(name, None)
    try:
        yield
    finally:
        for name in {*saved, *(k for k in sys.modules if k.startswith("torch."))}:
            original = saved.get(name, _ABSENT)
            if original is _ABSENT:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


def _fake_find_spec(result, calls):
    def find_spec(name):
        calls.append(name)
        # the real find_spec raises once a MagicMock stands in for the parent package
        if isinstance(sys.modules.get("torch"), MagicMock):
            raise ValueError("torch.__spec__ is not set")
        return result

    return find_spec


def test_absent_torch_stubs_all_three_names_with_one_probe(monkeypatch, torch_names_isolated):
    calls: list[str] = []
    monkeypatch.setattr(torch_stub.importlib.util, "find_spec", _fake_find_spec(None, calls))
    torch_stub.install_absent_torch_stubs()
    assert calls == ["torch"]
    assert all(isinstance(sys.modules[name], MagicMock) for name in _NAMES)


def test_present_torch_is_neither_imported_nor_stubbed(monkeypatch, torch_names_isolated):
    calls: list[str] = []
    monkeypatch.setattr(torch_stub.importlib.util, "find_spec", _fake_find_spec(object(), calls))
    torch_stub.install_absent_torch_stubs()
    assert calls == ["torch"]
    assert not any(name in sys.modules for name in _NAMES)
