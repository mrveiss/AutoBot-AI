# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Flagged and unflagged controls for the module-level root-constant detector (#18101 AC2).

Moved out of ``root_constant_single_source_18101_test.py`` so that file stays under the 600-line ceiling.
"""

from __future__ import annotations

import pytest
from repo_tests.root_constant_single_source_18101_test import root_constants


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("parents[1] root", "_R = Path(__file__).resolve().parents[1]\n", ["_R"]),
        ("parent chain", "_R = Path(__file__).parent.parent.parent\n", ["_R"]),
        ("annotated", "R: Path = pathlib.Path(__file__).resolve().parents[2]\n", ["R"]),
        ("dirname chain", "R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n", ["R"]),
        ("alias then climb", "_H = Path(__file__).resolve()\n_R = _H.parents[2]\nS = _H.parent.parent\n", ["_R", "S"]),
        ("a single hop is the module dir", "_D = Path(__file__).resolve().parent\n", []),
        ("parents[0] is the module dir", "_D = Path(__file__).resolve().parents[0]\n", []),
        ("a data file beside the module", 'Y = Path(__file__).parent.parent / "config" / "x.yaml"\n', []),
        ("canonical", "_R = project_root()\n", []),
        ("dirname joined to '..' is two hops", 'R = os.path.join(os.path.dirname(__file__), "..")\n', ["R"]),
        ("a parent joined to '..' is two hops", 'R = (Path(__file__).resolve().parent / "..").resolve()\n', ["R"]),
        ("a '..' chain is one hop each", 'R = Path(__file__).parent / ".." / ".."\n', ["R"]),
        ("one hop plus a name is the module dir", 'D = os.path.join(os.path.dirname(__file__), "lib")\n', []),
        ("a name bound to the dir, climbed once", "_D = Path(__file__).resolve().parent\nR = _D.parent\n", ["R"]),
        ("a name bound to the dir, parents[1] is three hops", "_D = Path(__file__).parent\nQ = _D.parents[1]\n", ["Q"]),
        ("a name bound to the dir, joined: judged where bound", "_D = Path(__file__).parent\nC = _D / 'x'\n", []),
        ("alias root then join: the alias is the one hit", "R = Path(__file__).parents[1]\nC = R / 'plugins'\n", ["R"]),
        (
            "inside try",
            "try:\n    X = Path(__file__).parents[3]\n" "except OSError:\n    Y = Path(__file__).parents[2]\n",
            ["X", "Y"],
        ),
        (
            "inside if",
            "if True:\n    A = Path(__file__).parents[2]\n" "else:\n    B = Path(__file__).parents[2]\n",
            ["A", "B"],
        ),
        ("inside with", "with ctx():\n    C = Path(__file__).parents[2]\n", ["C"]),
        ("inside a class body", "class K:\n    A = Path(__file__).parents[2]\n", []),
        ("not from __file__", "_R = other.parents[3]\n_Q = Path(sys.argv[0]).parent.parent\n", []),
        ("inside a function", "def f():\n    return Path(__file__).parents[2]\n", []),
    ],
)
def test_the_detector_has_flagged_and_unflagged_controls(label: str, source: str, expected: list[str]) -> None:
    assert root_constants(source) == expected, label
