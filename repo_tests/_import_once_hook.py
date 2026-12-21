# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Runtime half of the double-load guard (#22946): the hook that runs inside the sandboxed probe.

A module that executes twice in one process runs its import-time side effects twice. A heavy library whose
first import failed part-way is the worst case: nothing is left in ``sys.modules``, the next importer re-runs
the half-finished initialisation and dies somewhere else. The hook counts executions per ``__file__``; a
second execution -- under the same name (a retry, a reload, a ``sys.modules`` pop), a second name, or a
direct ``spec_from_file_location`` + ``exec_module`` -- fails
the probe, naming the file and both module names. It tracks first-party files under the roots given and the
heavy libraries below; the static half is ``DoubleLoadDetector``.
"""

from __future__ import annotations

from collections.abc import Sequence

#: Stateful libraries tracked wherever they live. ``cv2`` is left out: its package bootstrap pops and re-imports
#: itself by design (the package's own bootstrap loader in ``cv2/__init__.py``).
#: No other entry re-executes a file on a plain import, read in the CI venv (torch 2.14.1, transformers 5.19.0):
#: * torch/_dynamo/__init__.py has no exec_module, reload, sys.modules write or import_module call.
#: * torch/__init__.py ``__getattr__`` resolves lazy submodules through ``importlib.import_module`` (one execution,
#:   then cached), and ``_register_device_module`` only puts a module object in sys.modules; no file runs again.
#: * transformers/utils/import_utils.py ``_LazyModule._get_module`` is ``importlib.import_module`` (one
#:   execution). The two paths that DO re-execute a file are explicit calls, never made by an import:
#:   ``direct_transformers_import`` (no in-tree caller) and ``clear_import_cache``.
#: The sweep run that wires this hook in (after #22975 lands) is the evidence that holds on the real import.
HEAVY = (
    "torch", "torchvision", "torchaudio", "transformers", "sentence_transformers", "open_clip", "onnxruntime",
    "librosa", "pyannote", "vllm", "faiss", "chromadb", "tensorflow", "diskann",
)  # fmt: skip

_HOOK = """
import atexit as _atexit
import os as _os
import importlib.abc as _abc
import importlib.util as _util
import sys as _sys

_ROOTS = [_os.path.realpath(_r) for _r in @ROOTS@]
_HEAVY = frozenset(@HEAVY@)
_EXECUTED = {}
_DOUBLE = []
_ABORTED = {}


def _tracked(name, origin):
    if not origin or not origin.endswith((".py", ".so", ".pyd")):
        return False
    if name.split(".")[0] in _HEAVY:
        return True
    return "site-packages" not in origin and any(origin.startswith(r + _os.sep) for r in _ROOTS)


def _record(name, origin):
    names = _EXECUTED.setdefault(origin, [])
    names.append(name)
    if len(names) == 2:
        why = _ABORTED.get(origin)
        # The first run abandoned part-way is what makes a same-name second run happen (#23026): name it.
        tail = "; the first run was aborted by %s" % why if why else ""
        _DOUBLE.append("%s executed twice, first as %r then as %r%s" % (origin, names[0], names[1], tail))


def _describe(exc):
    # An exception whose __str__ raises must still reach the caller as itself (#23538 review): fall back to its type.
    try:
        text = repr(str(exc)[:300])[1:-1]  # repr escapes line separators (probe reads last line)
        return "%s: %s" % (type(exc).__name__, text)
    except Exception:
        return type(exc).__name__


def _watch(spec):
    loader = spec.loader
    origin = _os.path.realpath(spec.origin) if spec.origin else spec.origin  # a symlink alias is the same file
    run = getattr(loader, "exec_module", None)
    if run is None or getattr(loader, "_once_watched", False) or not _tracked(spec.name, origin):
        return

    def exec_module(module, _run=run, _name=spec.name, _origin=origin):
        _record(_name, _origin)
        try:
            return _run(module)
        except BaseException as exc:
            _ABORTED.setdefault(_origin, _describe(exc))
            raise

    try:
        loader.exec_module = exec_module
        loader._once_watched = True
    except (AttributeError, TypeError):
        pass


class _OnceFinder(_abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        for finder in list(_sys.meta_path):
            find = getattr(finder, "find_spec", None)
            if finder is self or find is None:
                continue
            spec = find(name, path, target)
            if spec is not None:
                _watch(spec)
                return spec
        return None


def _report():
    if _DOUBLE:
        _sys.stderr.write("HERMETIC_VIOLATION double load: " + "; ".join(_DOUBLE) + "\\n")
        _sys.stderr.flush()
        _os._exit(1)


_spec_from_file_location = _util.spec_from_file_location


def _direct_spec(name, location=None, *args, **kwargs):
    # A file loaded by hand (spec.loader.exec_module, as plugin_sdk/loader.py does) is counted too.
    spec = _spec_from_file_location(name, location, *args, **kwargs)
    if spec is not None:
        _watch(spec)
    return spec


_util.spec_from_file_location = _direct_spec
_sys.meta_path.insert(0, _OnceFinder())
_atexit.register(_report)
"""


def hook_source(roots: Sequence[str]) -> str:
    """The sitecustomize text that installs the hook; it runs after the sandbox source (which imports ``os``)."""
    return _HOOK.replace("@ROOTS@", repr(list(roots))).replace("@HEAVY@", repr(list(HEAVY)))
