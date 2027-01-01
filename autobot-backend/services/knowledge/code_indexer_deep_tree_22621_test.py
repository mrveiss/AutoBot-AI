# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A deep syntax tree is walked, and one file that cannot be parsed does not end the run (#22621)."""

from unittest.mock import patch

import pytest

from services.knowledge import code_indexer
from services.knowledge.code_graph_prune_test import SOURCE, _indexer, _Store, _tree

pytest.importorskip("tree_sitter_python", reason="tree-sitter-python not installed")

# Each operator adds one level to the tree: far past the interpreter's recursion limit.
_CHAIN = " + 1" * 5000


@pytest.mark.parametrize(
    ("extract", "path", "text"),
    [
        (code_indexer.extract_python, "deep.py", f"def outer():\n    return target(){_CHAIN}\n"),
        (code_indexer.extract_javascript, "deep.js", f"function outer() {{ return target(){_CHAIN}; }}\n"),
    ],
)
def test_a_very_deep_tree_is_walked_to_its_bottom(extract, path, text):
    if path.endswith(".js"):
        pytest.importorskip("tree_sitter_javascript", reason="tree-sitter-javascript not installed")

    extracted = extract(path, text.encode("utf-8"), SOURCE)

    assert [node["name"] for node in extracted["nodes"]] == ["outer"]
    assert [edge["target_name"] for edge in extracted["edges"]] == ["target"]


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_parsed_is_logged_and_the_run_goes_on(tmp_path):
    def extract(rel_path, content, source_id):
        if rel_path == "a.py":
            raise RecursionError("maximum recursion depth exceeded")
        return code_indexer.extract_python(rel_path, content, source_id)

    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def first():\n    pass\n", "b.py": "def later():\n    pass\n"})
    with patch.dict(code_indexer._EXTRACTORS, {".py": extract}), patch.object(code_indexer, "logger") as logger:
        result = await _indexer(store, tmp_path).index_directory(str(root))

    assert f"{SOURCE}:b.later" in store.records
    assert result.failed == 1
    assert result.errors == ["a.py: could not be read or parsed"]
    assert logger.exception.call_args.args[1] == "a.py"
