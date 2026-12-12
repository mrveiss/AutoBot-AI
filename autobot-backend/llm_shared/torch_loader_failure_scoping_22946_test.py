# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which import failures torch_loader remembers for the process, and for how much of it (#22946)."""

import importlib.abc
import importlib.util
import sys
import types

import pytest

from llm_shared import torch_loader
from llm_shared.torch_loader import LazyAttr, lazy_torch, recorded_failure


class _FailingTorch(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves ``import torch`` from a loader that raises *error*, optionally from a frame named ``torch``."""

    def __init__(self, error: Exception, inside_torch: bool) -> None:
        self.error, self.inside_torch, self.attempts = error, inside_torch, 0

    def find_spec(self, name, path=None, target=None):
        return importlib.util.spec_from_loader(name, self) if name == "torch" else None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        self.attempts += 1
        if self.inside_torch:
            exec(compile("raise error", "torch/__init__.py", "exec"), {"__name__": "torch", "error": self.error})
        raise self.error


@pytest.fixture
def fresh_loader(monkeypatch):
    monkeypatch.setattr(torch_loader, "_torch", None)
    monkeypatch.setattr(torch_loader, "_torch_error", None)
    monkeypatch.setattr(torch_loader, "_FAILED", {})
    monkeypatch.delitem(sys.modules, "torch", raising=False)

    def install(error: Exception, inside_torch: bool) -> _FailingTorch:
        finder = _FailingTorch(error, inside_torch)
        monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
        return finder

    return install


def test_an_assertion_error_from_torch_frames_is_cached_and_imported_once(fresh_loader):
    finder = fresh_loader(AssertionError("Artifact of type=precompile already registered"), inside_torch=True)
    for _ in range(2):
        with pytest.raises(AssertionError):
            lazy_torch()
    assert finder.attempts == 1
    assert recorded_failure("torch") is not None


def test_a_transient_os_error_outside_torch_frames_is_not_cached(fresh_loader):
    finder = fresh_loader(OSError("disk hiccup"), inside_torch=False)
    for _ in range(2):
        with pytest.raises(OSError):
            lazy_torch()
    assert finder.attempts == 2
    assert recorded_failure("torch") is None


def test_an_import_error_is_still_cached(fresh_loader):
    finder = fresh_loader(ImportError("no torch"), inside_torch=False)
    for _ in range(2):
        with pytest.raises(ImportError):
            lazy_torch()
    assert finder.attempts == 1


def test_a_failure_through_torch_frames_records_torch_for_dependents(fresh_loader):
    exc = AssertionError("half-initialised")
    try:
        exec(compile("raise error", "torch/x.py", "exec"), {"__name__": "torch.x", "error": exc})
    except AssertionError:
        pass
    torch_loader.record_failure("transformers", exc)
    assert recorded_failure("torch") is exc
    assert recorded_failure("transformers") is exc


def test_a_failed_attribute_lookup_leaves_sibling_attributes_and_the_package_alone(monkeypatch):
    monkeypatch.setattr(torch_loader, "_FAILED", {})
    pkg = types.ModuleType("scoped_pkg_22946")
    pkg.good = object()
    monkeypatch.setitem(sys.modules, "scoped_pkg_22946", pkg)
    broken, sibling = LazyAttr("scoped_pkg_22946", "missing"), LazyAttr("scoped_pkg_22946", "good")
    with pytest.raises(ImportError):
        broken._resolve()
    assert broken.failure is not None
    assert recorded_failure("scoped_pkg_22946") is None
    assert sibling._resolve() is pkg.good
    assert sibling.failure is None


def test_a_transient_os_error_through_a_lazy_attr_is_not_cached_and_the_package_not_recorded(monkeypatch):
    monkeypatch.setattr(torch_loader, "_FAILED", {})
    calls = []

    def flaky(name):
        calls.append(name)
        raise OSError("transient")

    monkeypatch.setattr(torch_loader.importlib, "import_module", flaky)
    proxy = LazyAttr("scoped_pkg_22946_b", "thing")
    for _ in range(2):
        with pytest.raises(OSError):
            proxy._resolve()
    assert len(calls) == 2
    assert proxy.failure is None
    assert recorded_failure("scoped_pkg_22946_b") is None


def test_one_classifier_decides_for_both_sites():
    assert torch_loader.is_cacheable_failure(ImportError("x"))
    assert torch_loader.is_cacheable_failure(RuntimeError("x"))
    assert not torch_loader.is_cacheable_failure(OSError("x"))
    assert not torch_loader.is_cacheable_failure(MemoryError())


def test_a_missing_export_is_cached_but_a_transient_lookup_error_is_not():
    assert torch_loader.is_cacheable_lookup_failure(AttributeError("missing"))
    assert torch_loader.is_cacheable_lookup_failure(ImportError("x"))
    assert not torch_loader.is_cacheable_lookup_failure(OSError("x"))
    assert not torch_loader.is_cacheable_failure(AttributeError("missing")), "the import site stays narrow"
