# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No post-approval action is registered without protection (#17161).

Each one is server-only (no caller writes its request), admin-only (only an administrator decides it) or has a
``review`` of its own (which refuses a decider). The actions are read from the registry after every production
registration function has run, never from a list kept here, so a new registration is covered as it lands.
"""

import importlib
import inspect

from services import approval_execution
from services.approval_execution_proposer_test import _module_name, _production_registration_sites

_EMPTY_REGISTRY = {
    "_REGISTRY": dict,
    "_PROPOSERS": dict,
    "_SERVER_ONLY": set,
    "_ADMIN_ONLY": set,
    "_DECISION_REVIEWS": dict,
    "_DECLINED_HANDLERS": dict,
    "_FREE_TEXT_KEYS": dict,
}


def _registration_functions(module) -> list:
    """The functions *module* itself defines that call ``register_post_approval_action``."""
    return [
        function
        for _, function in inspect.getmembers(module, inspect.isfunction)
        if function.__module__ == module.__name__ and "register_post_approval_action(" in inspect.getsource(function)
    ]


def _registering_modules() -> list:
    sites = _production_registration_sites()
    assert sites, "no production registration site found: the sweep looked in the wrong place"
    return [importlib.import_module(_module_name(site)) for site in sites]


def _register_everything(modules: list) -> None:
    for module in modules:
        functions = _registration_functions(module)
        assert functions, f"{module.__name__} registers an action outside a function this test can call"
        for register in functions:
            needed = [p for p in inspect.signature(register).parameters.values() if p.default is p.empty]
            register(*[None] * len(needed))  # a registration only stores what it is given until an approval runs


def test_every_registered_action_is_server_only_admin_only_or_reviewed(monkeypatch):
    # Before the registry is swapped: what an import registers belongs in the real one, a second import adds nothing.
    modules = _registering_modules()
    for name, empty in _EMPTY_REGISTRY.items():
        monkeypatch.setattr(approval_execution, name, empty())
    _register_everything(modules)

    registered = set(approval_execution.registered_action_proposers())
    assert registered, "the registry is empty: nothing was checked"
    protected = (
        approval_execution._SERVER_ONLY | approval_execution._ADMIN_ONLY | set(approval_execution._DECISION_REVIEWS)
    )
    unprotected = sorted(registered - protected)
    assert not unprotected, f"register these server_only, admin_only or with a review (#17161): {unprotected}"
