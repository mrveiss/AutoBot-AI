# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22450: a non-positive or non-finite acquire timeout falls back to 2.0."""

import importlib.util

import pytest

_VAR = "AUTOBOT_CONFIG_REGISTRY_REDIS_ACQUIRE_TIMEOUT_SECONDS"


def _fresh_registry_module():
    """Execute registry.py as a private module object.

    ``importlib.reload(config.registry)`` would rebind ``config.registry.ConfigRegistry`` to a NEW class in
    the shared module, leaving every test that imported the old class at module top clearing the wrong
    class state (it broke the #13128 re-entrancy test on the same xdist worker). A separate module object
    leaves ``sys.modules["config.registry"]`` and its class untouched.
    """
    from config import registry

    spec = importlib.util.spec_from_file_location("_registry_acquire_timeout_probe", registry.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("raw", ["0", "-1", "inf", "nan"])
def test_invalid_acquire_timeout_falls_back(monkeypatch, raw):
    monkeypatch.setenv(_VAR, raw)
    assert _fresh_registry_module().REDIS_ACQUIRE_TIMEOUT_SECONDS == 2.0
