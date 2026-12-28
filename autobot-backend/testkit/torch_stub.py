# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Shape the absent-torch MagicMock stub so code that inspects it still works (#13162, #23065)."""

import importlib.util
import sys
from unittest.mock import MagicMock


def configure_absent_torch_stub() -> None:
    """Make the ``torch`` MagicMock stub say "no CUDA" and expose a real ``Tensor`` class.

    #13162: a bare MagicMock returns a truthy ``torch.cuda.is_available()``, sending
    production code down the GPU branch. ``torch.cuda`` in sys.modules must be the
    same object as the parent's ``cuda`` child, or the two disagree.

    #22531/#23065: scipy's vendored array_api_compat/common/_helpers.py runs
    ``issubclass(cls, torch.Tensor)`` via ``_issubclass_fast`` when ``torch`` is in
    sys.modules; a MagicMock attribute is not a class, so ``import sklearn`` raised TypeError.
    """
    stub = sys.modules.get("torch")
    if not isinstance(stub, MagicMock):
        return
    stub.cuda.is_available.return_value = False
    stub.cuda.device_count.return_value = 0
    stub.cuda.get_device_capability.return_value = (0, 0)
    sys.modules["torch.cuda"] = stub.cuda
    stub.Tensor = type("Tensor", (), {})


_TORCH_STUB_NAMES = ("torch", "torch.nn", "torch.cuda")


def install_absent_torch_stubs() -> None:
    """Stub ``torch``, ``torch.nn`` and ``torch.cuda`` only when torch is not installed (#23021).

    The top-level probe runs ONCE, before any stub exists: ``find_spec`` raises ValueError once a
    MagicMock (no valid ``__spec__``) sits in sys.modules, so a per-name probe aborted on ``torch.nn``.
    An installed torch is never imported (``find_spec`` only locates it), so no worker pays for it.
    """
    if "torch" in sys.modules or importlib.util.find_spec("torch") is not None:
        return
    for name in _TORCH_STUB_NAMES:
        sys.modules.setdefault(name, MagicMock())
