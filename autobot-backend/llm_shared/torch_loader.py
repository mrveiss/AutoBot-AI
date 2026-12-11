# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared thread-safe lazy torch loader — Issue #12714 (round-3 of #12645).

A lazy ``import torch`` singleton was reimplemented across 9 modules
(``ai_hardware_accelerator``, the 4 ``llm_shared/optimization`` kernels,
``multimodal_processor`` + its ``vision``/``voice`` processors, and
``services/incremental_trainer``). Only one — ``optimization/flash_attention``
— used double-checked locking; the other 8 raced two threads past the
``if _torch is None`` check and could both attempt the import concurrently.

This module extracts that thread-safe pattern once. Torch is a heavy optional
dependency (NPU/GPU subsystem is feature-flagged, and many hosts — including
the startup-import-smoke CI job — run without it installed), so ``torch`` is
imported lazily inside :func:`lazy_torch`, never at module import time.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import threading
from typing import Any, Optional

_torch: Any = None
_torch_error: Optional[Exception] = None
_torch_lock = threading.Lock()


def lazy_torch(required: bool = True, error_message: Optional[str] = None) -> Any:
    """Return the torch module, importing it on first call (thread-safe).

    The result (module or import failure) is cached process-wide after the
    first attempt, so repeated calls are cheap regardless of which caller
    made the first one.

    Args:
        required: if True (default), a missing/broken torch install raises
            ``ImportError`` (or the originally raised exception, re-raised).
            If False, returns ``None`` instead.
        error_message: overrides the raised message when ``required=True``
            and torch is unavailable due to ``ImportError`` (matches each
            call site's original wording). Ignored when torch is available,
            or when the underlying failure was a ``RuntimeError`` (torch
            present but failed to initialize) — that is always re-raised
            unchanged, matching every original per-site implementation.

    Returns:
        The imported ``torch`` module, or ``None`` when ``required=False``
        and torch could not be imported.
    """
    global _torch, _torch_error  # noqa: PLW0603
    if _torch is None and _torch_error is None:
        with _torch_lock:
            if _torch is None and _torch_error is None:
                try:
                    import torch as _t  # noqa: PLC0415
                except (ImportError, RuntimeError) as exc:
                    _torch_error = exc
                else:
                    _torch = _t
    if _torch is None and required:
        if error_message and isinstance(_torch_error, ImportError):
            raise ImportError(error_message) from _torch_error
        raise _torch_error  # noqa: B904 - re-raising the cached original
    return _torch


def modules_available(*names: str) -> bool:
    """True when every named top-level module is installed, WITHOUT importing any of them.

    The module-level ``try: import transformers`` guards this replaces imported the whole ML stack
    (and torch with it) at module import time. Under the import-hermeticity sweep that import fails
    inside torch, ``transformers`` re-raises it as an ``ImportError`` the guard swallows, and the
    next module to import ``transformers`` re-runs torch's half-finished initialisation and dies on
    ``Artifact of type=precompile already registered`` (#22946). ``find_spec`` answers "is it
    installed" and imports nothing; a module already in ``sys.modules`` (a test double, an earlier
    import) counts as present.
    """
    for name in names:
        if sys.modules.get(name) is not None:
            continue
        try:
            if importlib.util.find_spec(name) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


class LazyAttr:
    """A module, or one attribute of it, imported on first use rather than at import time.

    ``LazyAttr("librosa")`` behaves as the ``librosa`` module and ``LazyAttr("transformers", "CLIPModel")``
    as the class: attribute access and calls forward to the real object, resolved through
    ``importlib.import_module`` at that moment. An import failure surfaces at the use site, where every
    caller already sits inside a broad ``except`` that reports the model as unavailable.
    """

    def __init__(self, module: str, attr: Optional[str] = None) -> None:
        self._module = module
        self._attr = attr

    def _resolve(self) -> Any:
        target = importlib.import_module(self._module)
        return getattr(target, self._attr) if self._attr else target

    def __getattr__(self, name: str) -> Any:
        # Dunder and own-slot probes (copy, pickle, inspect.unwrap, hasattr) must never trigger the import.
        if name.startswith("__") or name in ("_module", "_attr"):
            raise AttributeError(name)
        return getattr(self._resolve(), name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)
