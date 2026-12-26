#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18147 -- each form of a projection write, paired with a near miss that is not one.

The backend-wide check that uses the matcher is in ``one_knowledge_base_store_18122_test.py``.
"""

from __future__ import annotations

import ast

import pytest
from repo_tests._kb_projection import PREFILTER, state_aliases, writes_projection

from tools.lint import _parse_cache as parse_cache


def _writes(source: str) -> bool:
    tree = parse_cache.parse(source)
    aliases = state_aliases(tree)
    return any(writes_projection(node, aliases) for node in ast.walk(tree))


@pytest.mark.parametrize(
    ("form", "write", "near_miss"),
    [
        ("setattr", 'setattr(app.state, "knowledge_base", kb)', 'setattr(app.state, "knowledge_base_x", kb)'),
        ("dict", 'app.state.__dict__["knowledge_base"] = kb', 'cache["knowledge_base"] = kb'),
        ("tuple", "app.state.knowledge_base, x = kb, 1", "other.knowledge_base, x = kb, 1"),
        ("list", "[x, app.state.knowledge_base] = 1, kb", "[x, y] = 1, app.state.knowledge_base"),
        ("starred", "x, *app.state.knowledge_base = kbs", "x, *rest = app.state.knowledge_base"),
        ("alias", "state = app.state\nstate.knowledge_base = kb", "state = app.config\nstate.knowledge_base = kb"),
        (
            "annotated alias",
            "s: State = request.app.state\ns.knowledge_base = kb",
            "s = request.app.state\nkb = s.knowledge_base",
        ),
    ],
)
def test_each_write_form_is_seen_and_its_near_miss_is_not(form: str, write: str, near_miss: str) -> None:
    assert _writes(write), form
    assert not _writes(near_miss), form


@pytest.mark.parametrize(
    "source",
    ['setattr(app.state, "knowledge_base", kb)', "state = app.state\nstate.knowledge_base = kb"],
)
def test_the_prefilter_keeps_files_that_never_spell_the_attribute_chain(source: str) -> None:
    assert ".state.knowledge_base" not in source and PREFILTER in source
    assert _writes(source)
