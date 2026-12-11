# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LazyAttr, modules_available, cuda_available and the no-eager-ML-import invariant (#22946)."""

import ast
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from llm_shared import torch_loader
from llm_shared.torch_loader import LazyAttr, cuda_available, modules_available

BACKEND = Path(__file__).resolve().parents[1]
ML_MODULES = {"torch", "transformers", "librosa"}
# training/ is the dedicated training package: it needs torch by design and no API chain imports it.
ALLOWED_DIRS = {"training"}


def _eager_ml_imports(body):
    """Yield the line of each import of an ML module run at module import time (not in a def/class/TYPE_CHECKING)."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Import):
            yield from (node.lineno for a in node.names if a.name.split(".")[0] in ML_MODULES)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and node.module.split(".")[0] in ML_MODULES:
                yield node.lineno
        elif isinstance(node, ast.If):
            if "TYPE_CHECKING" not in ast.unparse(node.test):
                yield from _eager_ml_imports(node.body)
            yield from _eager_ml_imports(node.orelse)
        elif isinstance(node, ast.Try):
            for block in (node.body, node.orelse, node.finalbody, *[h.body for h in node.handlers]):
                yield from _eager_ml_imports(block)
        elif isinstance(node, (ast.With, ast.For, ast.While)):
            yield from _eager_ml_imports(node.body)


def test_no_backend_module_imports_torch_transformers_or_librosa_at_import_time():
    offenders = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND)
        if rel.parts[0] in ALLOWED_DIRS or path.name.endswith("_test.py") or "tests" in rel.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        offenders += [f"{rel}:{line}" for line in _eager_ml_imports(tree.body)]
    assert not offenders, f"eager ML import at module level (use LazyAttr / lazy_torch): {offenders}"


def test_importing_api_multimodal_leaves_torch_out_of_sys_modules():
    code = textwrap.dedent("""
        import sys
        sys.path[:0] = [%r, %r]
        import api.multimodal  # noqa: F401
        bad = sorted(m for m in ("torch", "transformers", "librosa") if m in sys.modules)
        print("LOADED:" + ",".join(bad))
        """) % (str(BACKEND), str(BACKEND.parent))
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=300, check=False)
    if "LOADED:" not in proc.stdout:
        pytest.skip(f"api.multimodal cannot be imported in this environment: {proc.stderr[-300:]}")
    assert proc.stdout.strip().endswith("LOADED:"), proc.stdout


def test_lazyattr_imports_nothing_on_dunder_or_own_slot_access(monkeypatch):
    calls = []
    monkeypatch.setattr(torch_loader.importlib, "import_module", lambda n: calls.append(n))
    proxy = LazyAttr("some_missing_module")
    for name in ("__wrapped__", "__deepcopy__", "_module", "_target"):
        if name == "_module" or name == "_target":
            getattr(proxy, name)
        else:
            with pytest.raises(AttributeError):
                getattr(proxy, name)
    assert calls == []


def test_lazyattr_forwards_attributes_calls_and_version(monkeypatch):
    stub = types.ModuleType("stub_ml")
    stub.__version__ = "9.9"
    stub.Thing = lambda x: x * 2
    monkeypatch.setitem(sys.modules, "stub_ml", stub)
    assert LazyAttr("stub_ml").__version__ == "9.9"
    assert LazyAttr("stub_ml", "Thing")(4) == 8
    assert LazyAttr("stub_ml").Thing(3) == 6


def test_lazyattr_caches_success_and_memoises_failure(monkeypatch):
    seen = []

    def fake_import(name):
        seen.append(name)
        raise AssertionError("Artifact of type=precompile already registered")

    monkeypatch.setattr(torch_loader.importlib, "import_module", fake_import)
    proxy = LazyAttr("broken_ml")
    for _ in range(3):
        with pytest.raises(ImportError):
            proxy.anything
    assert seen == ["broken_ml"], "a failed import must not be re-run"

    stub = types.ModuleType("good_ml")
    stub.x = 1
    monkeypatch.undo()
    monkeypatch.setitem(sys.modules, "good_ml", stub)
    good = LazyAttr("good_ml")
    assert good.x == 1 and good._target is stub


def test_modules_available_with_a_stub_and_with_a_missing_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "stub_present_ml", types.ModuleType("stub_present_ml"))
    assert modules_available("stub_present_ml")
    assert not modules_available("definitely_not_installed_ml_22946")
    assert not modules_available("stub_present_ml", "definitely_not_installed_ml_22946")


def test_cuda_available_is_false_for_a_broken_torch_install(monkeypatch):
    monkeypatch.setattr(torch_loader, "modules_available", lambda *n: True)

    def boom(**_):
        raise AssertionError("broken torch")

    monkeypatch.setattr(torch_loader, "lazy_torch", boom)
    assert cuda_available() is False
