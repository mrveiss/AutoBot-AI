# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Known-answer tests for the double-load detector (#22946): a positive and a negative sample per rule."""

import ast
import textwrap

import pytest

from code_intelligence.anti_pattern_detection.detectors.double_load import (
    EAGER,
    RE_EXEC,
    RETRY,
    TWO_NAMES,
    DoubleLoadDetector,
)
from code_intelligence.anti_pattern_detection.models import AntiPatternResult
from code_intelligence.anti_pattern_detection.types import AntiPatternSeverity, AntiPatternType


def _scan(source: str) -> list[AntiPatternResult]:
    source = textwrap.dedent(source)
    return DoubleLoadDetector().detect_file_level(ast.parse(source), "sample.py")


def _rules(source: str) -> list[str]:
    return [f.metrics["rule"] for f in _scan(source)]


POSITIVE = [
    (RETRY, "try:\n    import torch\nexcept ImportError:\n    import torch as t2\n"),
    (RETRY, "def f():\n    try:\n        import cv2\n    except ImportError:\n        pass\n    import cv2\n"),
    (RE_EXEC, "import sys\ndel sys.modules['x']\n"),
    (RE_EXEC, "import sys\nsys.modules.pop('x', None)\n"),
    (RE_EXEC, "import importlib\nimportlib.reload(m)\n"),
    (TWO_NAMES, "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"),
    (EAGER, "import torch\n"),
    (EAGER, "try:\n    from transformers import CLIPModel\nexcept ImportError:\n    CLIPModel = None\n"),
    # #23061 review: polarity of the guard, class bodies, one-of-many handlers, bare reload, one parent hop.
    (EAGER, "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    import torch\n"),
    (EAGER, "import typing\nif typing.TYPE_CHECKING:\n    pass\nelse:\n    import torch\n"),
    (EAGER, "class Model:\n    import torch\n"),
    (
        RETRY,
        "try:\n    import torch\nexcept ImportError:\n    pass\nexcept RuntimeError:\n    raise\nimport torch\n",
    ),
    (RE_EXEC, "from importlib import reload\nreload(m)\n"),
    (TWO_NAMES, "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent))\n"),
    (TWO_NAMES, "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parents[0]))\n"),
]

NEGATIVE = [
    (  # the finally always raises: nothing after the try runs, so the later import is unreachable
        RETRY,
        "try:\n    import tiny\nexcept ImportError:\n    pass\nfinally:\n    raise RuntimeError()\nimport tiny\n",
    ),
    (
        RETRY,
        "try:\n    import tiny\nfinally:\n    pass\nimport tiny\n",
    ),  # handler-free: a failure propagates before the later import
    (RETRY, "try:\n    import torch\nexcept ImportError:\n    torch = None\n"),
    (RETRY, "def f():\n    try:\n        import cv2\n    except ImportError:\n        return None\n    import cv2\n"),
    (RETRY, "try:\n    import a\nexcept ImportError:\n    import b\n"),
    (RE_EXEC, "import sys\nsys.modules['x'] = object()\n"),
    (RE_EXEC, "import importlib\nimportlib.import_module('x')\n"),
    (TWO_NAMES, "import os, sys\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))\n"),
    (TWO_NAMES, "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"),
    (EAGER, "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import torch\n"),
    (EAGER, "def f():\n    import torch\n    return torch\n"),
    (EAGER, "import asyncio\nfrom sqlalchemy.ext import asyncio as sa_asyncio\n"),
    (EAGER, "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    pass\nelse:\n    import torch\n"),
    (EAGER, "class Model:\n    def load(self):\n        import torch\n"),
    (
        RETRY,
        "try:\n    import torch\nexcept ImportError:\n    raise\nexcept RuntimeError:\n    raise\nimport torch\n",
    ),
    (RE_EXEC, "def reload(value):\n    return value\nreload(1)\n"),
    (TWO_NAMES, "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"),
]


@pytest.mark.parametrize("rule,source", POSITIVE)
def test_a_double_load_shape_is_flagged_with_its_rule(rule, source):
    assert rule in _rules(source)


@pytest.mark.parametrize("rule,source", NEGATIVE)
def test_the_safe_shape_is_not_flagged_for_that_rule(rule, source):
    assert rule not in _rules(source)


def test_a_retry_names_both_import_sites_with_lines():
    source = "try:\n    import torch\nexcept ImportError:\n    import torch\n"
    found = [f for f in _scan(source) if f.metrics["rule"] == RETRY]
    assert len(found) == 1
    assert [s["line"] for s in found[0].metrics["sites"]] == [2, 4]
    assert "sample.py:2 and sample.py:4" in found[0].description
    assert found[0].pattern_type is AntiPatternType.DOUBLE_LOAD
    assert found[0].severity is AntiPatternSeverity.HIGH


@pytest.mark.parametrize(
    "source",
    [
        "import importlib\nimportlib.reload(m)  # double-load: ok (reload is the feature)\n",
        "import importlib\nx = '# double-load: ok (reason)'; importlib.reload(m)\n",
        "import sys\ndel sys.modules['m']  # double-load: ok (reason)\n",
    ],
)
def test_a_marked_reload_is_still_reported_there_is_no_exemption(source):
    assert RE_EXEC in _rules(source)


def test_a_marked_retry_and_a_marked_second_name_are_still_reported():
    retry = (
        "try:\n    import torch  # double-load: ok (x)\nexcept ImportError:\n    import torch  # double-load: ok (x)\n"
    )
    two = "import os, sys\nsys.path.insert(0, os.path.dirname(__file__))  # double-load: ok (x)\n"
    assert RETRY in _rules(retry)
    assert TWO_NAMES in _rules(two)


def test_an_eager_heavy_import_is_the_lowest_severity():
    (finding,) = _scan("import torch\n")
    assert finding.severity is AntiPatternSeverity.LOW


def test_the_analyzer_runs_the_detector():
    from code_intelligence.anti_pattern_detection.analyzer import AntiPatternSuiteAnalyzer

    source = "try:\n    import torch\nexcept ImportError:\n    import torch\n"
    found = AntiPatternSuiteAnalyzer()._run_file_level_detections(ast.parse(source), "s.py")
    assert any(f.pattern_type is AntiPatternType.DOUBLE_LOAD for f in found)


def test_a_del_of_sys_modules_is_reported_even_under_an_identity_check():
    """No exemption, however the delete is guarded."""
    checked = "import sys\nif sys.modules.get(name) is stub:\n    del sys.modules[name]\n"
    assert RE_EXEC in _rules(checked)


def test_a_retry_nested_in_a_handler_is_reported_once():
    source = (
        "try:\n    import a\nexcept ImportError:\n"
        "    try:\n        import torch\n    except ImportError:\n        import torch\n"
    )
    assert _rules(source).count(RETRY) == 1
