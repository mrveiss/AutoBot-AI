# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load the genuine ``llm_shared/cache.py`` for a test (#23584).

The backend conftest stubs ``llm_shared.cache``, and a fake keyer only proves what it was handed, not what
changes the key. The file is loaded under its own name, so the stub stays in place for every other test.
"""

import importlib.util
from types import ModuleType

from autobot_shared.paths import project_root


def load_real_llm_cache() -> ModuleType:
    """A fresh copy of the real ``llm_shared/cache.py`` under a private name."""
    path = project_root() / "autobot-backend" / "llm_shared" / "cache.py"
    spec = importlib.util.spec_from_file_location("llm_shared_cache_real_23584", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
