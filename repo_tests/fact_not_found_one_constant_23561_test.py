# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guard relation producers and consumers against embedded missing-fact messages."""

import ast

import pytest

from repo_tests._paths import repo_root

from tools.lint._parse_cache import parse

BACKEND = repo_root() / "autobot-backend"


def _tree(relative_path):
    return parse((BACKEND / relative_path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", ["knowledge/relations.py", "api/knowledge_relations.py"])
def test_fact_not_found_one_constant(path):
    message = next(
        ast.literal_eval(node.value)
        for node in _tree("knowledge/fact_delete.py").body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "FACT_NOT_FOUND" for target in node.targets)
    )
    restatements = [
        node.lineno
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and message.casefold() in node.value.casefold()
    ]
    assert not restatements, f"{path} must use FACT_NOT_FOUND at lines {restatements}"
