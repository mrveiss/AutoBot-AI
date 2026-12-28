# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real `code_intelligence.bug_predictor` for tests (#22142).

The backend conftest stubs the module with a MagicMock, and `code_intelligence/conftest.py` only swaps the
real one in after `api/` is collected. A test that needs the real classes loads the file under one private
name, so every test shares one real copy.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

MODULE_NAME = "_real_bug_predictor_12384"
_SOURCE = Path(__file__).resolve().parents[1] / "code_intelligence" / "bug_predictor.py"


def load_real_bug_predictor() -> ModuleType:
    """The real bug_predictor module, executed once per process."""
    if MODULE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(MODULE_NAME, _SOURCE)
        module = importlib.util.module_from_spec(spec)
        module.__package__ = "code_intelligence"
        sys.modules[MODULE_NAME] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(MODULE_NAME, None)
            raise
    return sys.modules[MODULE_NAME]
