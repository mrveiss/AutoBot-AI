# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The data-root redirect is installed before any other ``pytest_configure`` runs (#22259).

``autobot-backend/conftest.py::pytest_configure`` imports backend modules that build import-time singletons
(``context_aware_decision`` builds a ``MemoryManager``). Those resolve ``runtime_data_dir`` once, so the redirect
must already be set; otherwise they keep the cwd-relative ``data/unified_memory.db`` and write into the repo.
"""

from repo_tests import data_root_isolation


def test_the_redirect_is_configured_before_other_plugins_import_the_backend() -> None:
    marks = getattr(data_root_isolation.pytest_configure, "pytest_impl", {})
    assert marks.get("tryfirst") is True


def _call_order(pytestconfig) -> list[tuple[str, str]]:
    """``(plugin file, plugin name)`` of every ``pytest_configure`` impl, in the order pluggy calls them."""
    impls = pytestconfig.pluginmanager.hook.pytest_configure.get_hookimpls()
    return [(str(getattr(i.plugin, "__file__", "")), i.plugin_name) for i in reversed(impls)]


def test_the_redirect_runs_before_every_conftest_configure(pytestconfig) -> None:
    """Behaviour, not the marker: in this session's real call order the redirect precedes each conftest's configure.

    The backend conftest's configure imports modules that build import-time singletons; when it is loaded it must
    come after the redirect. When it is not (``repo_tests`` run alone) the redirect must still precede every
    other conftest's configure, so the assertion never reduces to a skip.
    """
    order = _call_order(pytestconfig)
    ours = [n for n, (path, _) in enumerate(order) if path.endswith("repo_tests/data_root_isolation.py")]
    assert len(ours) == 1, f"the redirect plugin has {len(ours)} pytest_configure impls: {order}"
    conftests = [n for n, (path, _) in enumerate(order) if path.endswith("conftest.py")]
    late = [order[n][0] for n in conftests if n < ours[0]]
    assert not late, f"conftest configure hooks that run before the data-root redirect: {late}"
