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

from autobot_shared.logging_manager import get_logger

_torch: Any = None
_torch_error: Optional[Exception] = None
_torch_lock = threading.Lock()

#: Top-level packages whose import runs torch's own initialisation. When one of them fails INSIDE torch, torch's
#: half-finished init is gone from sys.modules and the next ``import torch`` re-runs it (#22946).
_TORCH_DEPENDENT = frozenset(
    {"torch", "torchvision", "torchaudio", "transformers", "sentence_transformers", "pyannote", "vllm", "open_clip"}
)
#: Process-wide record of the first import failure per top-level package, shared by every loader and every
#: ``LazyAttr``: a package that failed to import is never imported a second time in this process.
_FAILED: dict[str, Exception] = {}


def _top(module: str) -> str:
    return module.split(".")[0]


def recorded_failure(module: str) -> Optional[Exception]:
    """The first import failure recorded for *module*'s top-level package (or for torch it depends on)."""
    top = _top(module)
    if top in _FAILED:
        return _FAILED[top]
    return _FAILED.get("torch") if top in _TORCH_DEPENDENT else None


def _failed_inside_torch(exc: BaseException) -> bool:
    """True when *exc* was raised from a frame inside the ``torch`` package: torch's own init died partway."""
    tb = exc.__traceback__
    while tb is not None:
        name = tb.tb_frame.f_globals.get("__name__", "")
        if name == "torch" or name.startswith("torch."):
            return True
        tb = tb.tb_next
    return False


def is_cacheable_failure(exc: BaseException) -> bool:
    """Whether an import failure is permanent enough to remember for the process (#22946).

    ``ImportError`` and ``RuntimeError`` are the ordinary shapes of a missing or broken install; anything else
    (``AssertionError`` and the like) counts only when it was raised from torch's own frames, which means torch's
    half-finished init is gone and a retry would re-run it. A transient ``OSError`` or ``MemoryError`` outside
    torch says nothing lasting, so it is re-raised uncached.
    """
    return isinstance(exc, (ImportError, RuntimeError)) or _failed_inside_torch(exc)


def is_cacheable_lookup_failure(exc: BaseException) -> bool:
    """Whether a failed attribute lookup on an imported package is permanent (#22946).

    A missing export (``AttributeError``) does not change while the package stays loaded, so it is remembered
    like an import failure; a lazy submodule import behind the attribute is classified by ``is_cacheable_failure``.
    """
    return isinstance(exc, AttributeError) or is_cacheable_failure(exc)


def record_failure(module: str, exc: Exception, *, package_wide: bool = True) -> None:
    """Record *exc* as the one failure of *module*'s package.

    ``package_wide=False`` is for a failure to resolve ONE attribute of an importable package (its submodule
    behind that export failed): the package itself imported, so its other exports stay usable and only torch,
    if the failure ran through torch's frames, is recorded.

    It is copied to torch only when the traceback runs through torch's own frames: a plain
    ``ModuleNotFoundError`` for an uninstalled optional package (pyannote, vllm) says nothing about torch,
    and must not make ``lazy_torch()`` raise on a host where torch works.
    """
    top = _top(module)
    if package_wide:
        _FAILED.setdefault(top, exc)
    if top in _TORCH_DEPENDENT and _failed_inside_torch(exc):
        _FAILED.setdefault("torch", exc)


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
                _torch_error = recorded_failure("torch")
            if _torch is None and _torch_error is None:
                try:
                    import torch as _t  # noqa: PLC0415
                except Exception as exc:  # noqa: BLE001 - classified below; transient errors are re-raised uncached
                    if not is_cacheable_failure(exc):
                        raise  # a transient OSError/MemoryError outside torch must not poison the process (#22946)
                    _torch_error = exc
                    record_failure("torch", exc)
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

    "Present" means INSTALLED, not importable: a broken install passes this and fails at first use, so
    every first-use site must sit inside a broad ``except`` (see :class:`LazyAttr`).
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


def cuda_available() -> bool:
    """True when torch imports AND reports CUDA; any torch failure (missing, broken install) reads as absent."""
    if not modules_available("torch"):
        return False
    try:
        return bool(lazy_torch().cuda.is_available())
    except Exception:  # noqa: BLE001 - a broken torch install must report cuda absent, not raise (#22946)
        return False


def build_or_none(factory: Any) -> Any:
    """``factory()``, or None when building it fails (first use imports torch; a broken install must degrade)."""
    try:
        return factory()
    except Exception as exc:  # noqa: BLE001 - torch init can raise AssertionError, not only ImportError
        get_logger(__name__).warning("ML dependencies not available, degrading: %s", exc)
        return None


class LazyAttr:
    """A module, or one attribute of it, imported on first use rather than at import time.

    ``LazyAttr("librosa")`` behaves as the ``librosa`` module and ``LazyAttr("transformers", "CLIPModel")``
    as the class: attribute access and calls forward to the real object, resolved through
    ``importlib.import_module`` on first use. Every caller sits inside a broad ``except`` that reports the
    model as unavailable. The first success is cached; the first failure is memoised and re-raised as
    ``ImportError`` on every later use (as :func:`lazy_torch` does), so a half-initialised torch is never
    imported a second time (#22946).

    Limits (it is a forwarding proxy, not the object): dunder access (``__version__``, ``__name__`` and the
    rest) is not forwarded except ``__version__``; ``isinstance(x, proxy)`` and subclassing a proxy do not
    work, so resolve it first (``proxy._resolve()``) where the real class is needed.
    """

    def __init__(self, module: str, attr: Optional[str] = None) -> None:
        self._module = module
        self._attr = attr
        self._target: Any = None
        self._error: Optional[Exception] = None
        self._lock = threading.Lock()

    @property
    def failure(self) -> Optional[Exception]:
        """The memoised first failure of this proxy (import or attribute lookup), or ``None``."""
        return self._error

    def _import_once(self) -> None:
        """Import the package, then look up the attribute; a failed attribute never poisons the package record."""
        try:
            target = importlib.import_module(self._module)
        except Exception as exc:  # noqa: BLE001 - classified: a transient error is re-raised uncached
            if not is_cacheable_failure(exc):
                raise
            self._error = exc
            record_failure(self._module, exc)
            return
        try:
            self._target = getattr(target, self._attr) if self._attr else target
        except Exception as exc:  # noqa: BLE001 - the lazy export's submodule failed; the package itself imported
            if not is_cacheable_lookup_failure(exc):
                raise
            self._error = exc
            record_failure(self._module, exc, package_wide=False)

    def _resolve(self) -> Any:
        if self._target is None and self._error is None:
            with self._lock:
                if self._target is None and self._error is None:
                    self._error = recorded_failure(self._module)
                if self._target is None and self._error is None:
                    self._import_once()
        if self._error is not None:
            raise ImportError(f"{self._module} is not importable: {self._error!r}") from self._error
        return self._target

    def __getattr__(self, name: str) -> Any:
        # Dunder and own-slot probes (copy, pickle, inspect.unwrap, hasattr) must never trigger the import.
        if name == "__version__":
            return getattr(self._resolve(), name)
        if name.startswith("__") or name in ("_module", "_attr", "_target", "_error", "_lock", "failure"):
            raise AttributeError(name)
        return getattr(self._resolve(), name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)
