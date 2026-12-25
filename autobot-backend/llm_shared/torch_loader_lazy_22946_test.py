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

from autobot_shared.testfile_names import is_test_filename
from llm_shared import torch_loader
from llm_shared.torch_loader import LazyAttr, cuda_available, lazy_torch, modules_available

BACKEND = Path(__file__).resolve().parents[1]
ML_MODULES = {"torch", "transformers", "librosa", "pyannote", "vllm", "cv2", "faiss", "chromadb", "diskann"}
TORCH_FAMILY = {"torch", "transformers", "librosa", "pyannote", "vllm"}
# `training` imports torch at its top by design, so a module-level import of it is as eager as `import torch`:
# it counts as an ML module for every file OUTSIDE training/ (the package's own files are the only exemption).
HEAVY_PACKAGES = ML_MODULES | {"training"}


def _heavy(name):
    return bool(name) and name.split(".")[0] in HEAVY_PACKAGES


# scope-walk: code run at import time, so class bodies are entered
def _dynamic_import_lines(stmt):
    """Lines of `importlib.import_module("torch")` / `__import__("torch")` run by *stmt* at import time."""
    todo = [stmt]
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            func = ast.unparse(node.func)
            if func in ("importlib.import_module", "import_module", "__import__") and _heavy(node.args[0].value):
                yield node.lineno
        todo.extend(ast.iter_child_nodes(node))


def _eager_ml_imports(body):
    """Yield the line of each ML import run at module import time (class bodies too; not def or TYPE_CHECKING)."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(node, ast.ClassDef):
            yield from _eager_ml_imports(node.body)
        elif isinstance(node, ast.Import):
            yield from (node.lineno for a in node.names if _heavy(a.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and _heavy(node.module):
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
        else:
            yield from _dynamic_import_lines(node)


def _offenders(sources):
    return [f"{name}:{line}" for name, text in sources for line in _eager_ml_imports(ast.parse(text).body)]


def test_the_scanner_flags_class_bodies_dynamic_imports_and_the_training_package():
    flagged = _offenders(
        [
            ("cls", "class A:\n    import torch\n"),
            ("dyn", "import importlib\nm = importlib.import_module('torch')\n"),
            ("dunder", "m = __import__('transformers')\n"),
            ("train", "from training.completion_trainer import CompletionTrainer\n"),
            ("try", "try:\n    import librosa\nexcept ImportError:\n    pass\n"),
        ]
    )
    assert len(flagged) == 5, flagged
    clean = _offenders(
        [
            ("def", "def f():\n    import torch\n    return __import__('torch')\n"),
            ("tc", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import torch\n"),
        ]
    )
    assert clean == []


def test_no_backend_module_imports_torch_transformers_or_librosa_at_import_time():
    sources = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND)
        if rel.parts[0] == "training" or is_test_filename(path.name) or "tests" in rel.parts:
            continue
        try:
            sources.append((str(rel), path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    try:
        offenders = _offenders(sources)
    except SyntaxError as exc:
        pytest.fail(f"cannot parse a backend module: {exc}")
    assert not offenders, f"eager ML import at module level (use LazyAttr / lazy_torch): {offenders}"


@pytest.mark.parametrize("module", ["api.multimodal", "api.vision"])
def test_importing_the_multimodal_api_leaves_torch_out_of_sys_modules(module):
    code = textwrap.dedent("""
        import sys
        sys.path[:0] = [%r, %r]
        import %s  # noqa: F401
        bad = sorted(m for m in %r if m in sys.modules)
        print("LOADED:" + ",".join(bad))
        """) % (str(BACKEND), str(BACKEND.parent), module, tuple(sorted(TORCH_FAMILY)))
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=300, check=False)
    if "LOADED:" not in proc.stdout:
        if "ModuleNotFoundError" in proc.stderr:
            pytest.skip(f"{module} needs a dependency this environment lacks: {proc.stderr[-300:]}")
        pytest.fail(f"{module} failed to import: {proc.stderr[-600:]}")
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
        raise RuntimeError("Artifact of type=precompile already registered")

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


def _raised_inside_torch():
    """An AssertionError whose traceback runs through a frame of a module named ``torch._inductor``."""
    scope = {"__name__": "torch._inductor.fake"}
    exec("def boom():\n    raise AssertionError('Artifact of type=precompile already registered')", scope)
    try:
        scope["boom"]()
    except AssertionError as exc:
        return exc


def test_a_failure_inside_torch_is_recorded_once_for_every_torch_dependent(monkeypatch):
    monkeypatch.setattr(torch_loader, "_FAILED", {})
    seen = []
    boom = _raised_inside_torch()

    def fake_import(name):
        seen.append(name)
        raise boom

    monkeypatch.setattr(torch_loader.importlib, "import_module", fake_import)
    with pytest.raises(ImportError):
        LazyAttr("transformers", "CLIPModel").anything
    for second in (
        LazyAttr("transformers", "Wav2Vec2Model"),
        LazyAttr("sentence_transformers"),
        LazyAttr("pyannote.audio"),
    ):
        with pytest.raises(ImportError):
            second.anything
    assert seen == ["transformers"], "torch's failed init must never be re-run by another importer"
    monkeypatch.setattr(torch_loader, "_torch", None)
    monkeypatch.setattr(torch_loader, "_torch_error", None)
    assert lazy_torch(required=False) is None


def test_a_missing_optional_package_does_not_poison_torch(monkeypatch):
    monkeypatch.setattr(torch_loader, "_FAILED", {})

    def fake_import(name):
        raise ModuleNotFoundError("No module named 'pyannote'", name="pyannote")

    monkeypatch.setattr(torch_loader.importlib, "import_module", fake_import)
    with pytest.raises(ImportError):
        LazyAttr("pyannote.audio", "Pipeline").anything
    assert torch_loader.recorded_failure("torch") is None
    assert torch_loader.recorded_failure("transformers") is None
    assert torch_loader.recorded_failure("pyannote.audio") is not None
    monkeypatch.setattr(torch_loader, "_torch", None)
    monkeypatch.setattr(torch_loader, "_torch_error", None)
    fake = types.ModuleType("torch")
    monkeypatch.setitem(sys.modules, "torch", fake)
    assert lazy_torch() is fake


def test_a_failure_from_a_non_torch_frame_does_not_poison_torch(monkeypatch):
    monkeypatch.setattr(torch_loader, "_FAILED", {})
    scope = {"__name__": "pyannote.audio.core"}
    exec("def boom():\n    raise AssertionError('broken pyannote init')", scope)
    try:
        scope["boom"]()
    except AssertionError as exc:
        failure = exc
    monkeypatch.setattr(torch_loader.importlib, "import_module", lambda name: (_ for _ in ()).throw(failure))
    with pytest.raises(
        AssertionError
    ):  # outside torch's frames the classifier calls it transient: re-raised, not cached
        LazyAttr("pyannote.audio", "Pipeline").anything
    assert torch_loader.recorded_failure("torch") is None
    assert torch_loader.recorded_failure("pyannote.audio") is None
