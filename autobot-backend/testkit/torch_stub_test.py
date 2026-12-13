# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""install_absent_torch_stubs probes torch once and never imports an installed torch (#23021)."""

import sys
from unittest.mock import MagicMock

from testkit import torch_stub

_NAMES = ("torch", "torch.nn", "torch.cuda")


def _fake_find_spec(result, calls):
    def find_spec(name):
        calls.append(name)
        # the real find_spec raises once a MagicMock stands in for the parent package
        if isinstance(sys.modules.get("torch"), MagicMock):
            raise ValueError("torch.__spec__ is not set")
        return result

    return find_spec


def test_absent_torch_stubs_all_three_names_with_one_probe(monkeypatch):
    for name in _NAMES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    calls: list[str] = []
    monkeypatch.setattr(torch_stub.importlib.util, "find_spec", _fake_find_spec(None, calls))
    torch_stub.install_absent_torch_stubs()
    assert calls == ["torch"]
    assert all(isinstance(sys.modules[name], MagicMock) for name in _NAMES)


def test_present_torch_is_neither_imported_nor_stubbed(monkeypatch):
    for name in _NAMES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    calls: list[str] = []
    monkeypatch.setattr(torch_stub.importlib.util, "find_spec", _fake_find_spec(object(), calls))
    torch_stub.install_absent_torch_stubs()
    assert calls == ["torch"]
    assert not any(name in sys.modules for name in _NAMES)
