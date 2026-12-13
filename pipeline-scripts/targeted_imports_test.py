# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests of the importers rule (relative imports, package initialisers), run against fixed sources (#23083)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import targeted_tests as tt  # noqa: E402

ROOTS = ["autobot-backend", "autobot_shared", "."]
SLM_ROOTS = ["autobot-backend", "autobot_shared", ".", "autobot-slm-backend"]


def _relative_tests() -> dict[str, str]:
    """Imagined test files (path -> source), built per call (the stranded-recorder guard, #15566)."""
    return {
        "autobot-backend/llm_shared/base_provider_concurrency_test.py": "from .admission import AdmissionPriority\n",
        "autobot-backend/llm_shared/test_dot.py": "from . import admission\n",
        "autobot-backend/llm_shared/sub/test_up.py": "from ..admission import X\nfrom .. import admission as a\n",
        "autobot-backend/llm_shared/test_other_sibling.py": "from .other import X\n",
        "autobot-backend/llm_shared/test_too_far.py": "from ....admission import X\n",
        "autobot-backend/tests/test_unrelated.py": "from .admission import X\n",
    }


def test_a_relative_import_is_resolved_from_the_tests_own_package() -> None:
    found = tt.importer_tests(["autobot-backend/llm_shared/admission.py"], _relative_tests(), ROOTS)
    assert found == [
        "autobot-backend/llm_shared/base_provider_concurrency_test.py",
        "autobot-backend/llm_shared/sub/test_up.py",
        "autobot-backend/llm_shared/test_dot.py",
    ]


def test_relative_import_resolution_climbs_levels_and_never_above_the_top_package() -> None:
    assert tt.imported_names("from .x import y\n", ["a.b"]) >= {"a.b.x", "a.b.x.y"}
    assert tt.imported_names("from ..x import y\n", ["a.b"]) >= {"a.x", "a.x.y"}
    assert tt.imported_names("from . import x\n", ["a.b"]) == {"a.b", "a.b.x"}
    assert tt.imported_names("from ... import x\n", ["a.b"]) == set()
    assert tt.imported_names("from .x import y\n") == set(), "no package known: nothing to resolve against"


def test_a_relative_import_keeps_the_backend_and_slm_namespaces_apart() -> None:
    tests = {
        "autobot-slm-backend/pkg/test_a.py": "from .m import x\n",
        "autobot-backend/pkg/test_a.py": "from .m import x\n",
    }
    assert tt.importer_tests(["autobot-backend/pkg/m.py"], tests, SLM_ROOTS) == ["autobot-backend/pkg/test_a.py"]
    assert tt.importer_tests(["autobot-slm-backend/pkg/m.py"], tests, SLM_ROOTS) == [
        "autobot-slm-backend/pkg/test_a.py"
    ]


def test_a_changed_package_initialiser_selects_importers_of_its_child_modules_only() -> None:
    tests = {
        "autobot-backend/api/chat_test.py": "from api.chat import send\n",
        "autobot-backend/api/deep_test.py": "import api.v1.items\n",
        "autobot-backend/tests/test_pkg.py": "import api\n",
        "autobot-backend/tests/test_sibling_pkg.py": "import api_extra.x\n",
    }
    found = tt.importer_tests(["autobot-backend/api/__init__.py"], tests, ROOTS)
    assert found == [
        "autobot-backend/api/chat_test.py",
        "autobot-backend/api/deep_test.py",
        "autobot-backend/tests/test_pkg.py",
    ]


def test_an_ordinary_module_does_not_match_the_children_of_its_own_name() -> None:
    tests = {"autobot-backend/tests/test_child.py": "import services.chat.sub\n"}
    assert tt.importer_tests(["autobot-backend/services/chat.py"], tests, ROOTS) == []
