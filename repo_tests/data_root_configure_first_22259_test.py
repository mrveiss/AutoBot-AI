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
