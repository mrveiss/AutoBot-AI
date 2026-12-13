# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for the canonical code-graph node identity (#13470)."""

import ast

from autobot_shared.code_graph.identity import (
    compute_node_id,
    import_from_targets,
    module_path_from_file,
    module_path_from_rel_path,
    resolve_import_from_module,
)


def test_module_path_from_rel_path_python() -> None:
    assert module_path_from_rel_path("services/knowledge/code_indexer.py") == "services.knowledge.code_indexer"


def test_module_path_from_rel_path_vue() -> None:
    assert module_path_from_rel_path("src/components/Foo.vue") == "src.components.Foo"


def test_module_path_from_rel_path_normalises_backslashes() -> None:
    assert module_path_from_rel_path("services\\knowledge\\code_indexer.py") == "services.knowledge.code_indexer"


def test_compute_node_id_module_level() -> None:
    assert compute_node_id("greet", "module") == "module.greet"


def test_compute_node_id_method() -> None:
    assert compute_node_id("run", "module", parent_class="Greeter") == "module.Greeter.run"


def test_compute_node_id_is_stable() -> None:
    first = compute_node_id("run", "pkg.module", parent_class="Greeter")
    second = compute_node_id("run", "pkg.module", parent_class="Greeter")
    assert first == second


def test_compute_node_id_disambiguates_same_basename_files() -> None:
    """The stem-only scheme this replaces collided here; the dotted one does not (#13470)."""
    a = compute_node_id("run", module_path_from_rel_path("pkg_a/utils.py"))
    b = compute_node_id("run", module_path_from_rel_path("pkg_b/utils.py"))
    assert a != b


# --- Level-aware ``from ... import`` resolution (#17583) ---------------------------------------------------------


def _from(source: str) -> ast.ImportFrom:
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.ImportFrom)
    return node


def test_resolve_level_zero_is_unchanged() -> None:
    assert resolve_import_from_module(_from("from plugin_manager import X"), "pkg.mod") == "plugin_manager"


def test_resolve_level_one_uses_the_containing_package() -> None:
    node = _from("from .plugin_manager import X")
    assert (
        resolve_import_from_module(node, "autobot_shared.plugin_sdk.__init__")
        == "autobot_shared.plugin_sdk.plugin_manager"
    )
    assert (
        resolve_import_from_module(node, "autobot_shared.plugin_sdk.base") == "autobot_shared.plugin_sdk.plugin_manager"
    )


def test_resolve_level_two_climbs_one_package() -> None:
    node = _from("from ..outer.thing import X")
    assert resolve_import_from_module(node, "pkg.inner.mod") == "pkg.outer.thing"
    assert resolve_import_from_module(node, "pkg.inner.__init__") == "pkg.outer.thing"


def test_resolve_relative_without_context_or_past_the_top_is_unresolved() -> None:
    assert resolve_import_from_module(_from("from .x import y"), None) is None
    assert resolve_import_from_module(_from("from ... import y"), "pkg.mod") is None


def test_relative_and_absolute_same_tail_are_different_targets() -> None:
    """Contrast pair: the phantom-cycle precondition of #17583."""
    relative = import_from_targets(_from("from .plugin_manager import X"), "autobot_shared.plugin_sdk.__init__")
    absolute = import_from_targets(_from("from plugin_manager import X"), "autobot_shared.plugin_sdk.__init__")
    assert relative == ["autobot_shared.plugin_sdk.plugin_manager"]
    assert absolute == ["plugin_manager"]


def test_from_dot_import_submodule_resolves_to_the_submodule() -> None:
    node = _from("from . import base, hooks")
    assert import_from_targets(node, "pkg.sub.__init__") == ["pkg.sub.base", "pkg.sub.hooks"]
    assert import_from_targets(_from("from .. import peer"), "pkg.sub.mod") == ["pkg.peer"]


def test_from_dot_star_import_targets_the_package() -> None:
    assert import_from_targets(_from("from . import *"), "pkg.sub.mod") == ["pkg.sub"]


def test_module_path_from_file_walks_init_packages(tmp_path) -> None:
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "sub" / "mod.py").write_text("", encoding="utf-8")
    (tmp_path / "loose.py").write_text("", encoding="utf-8")
    assert module_path_from_file(tmp_path / "pkg" / "sub" / "mod.py") == "pkg.sub.mod"
    assert module_path_from_file(tmp_path / "pkg" / "sub" / "__init__.py") == "pkg.sub.__init__"
    assert module_path_from_file(tmp_path / "loose.py") == "loose"


def test_resolve_relative_reaching_the_package_root_or_beyond_is_unresolved() -> None:
    """``from ..x`` in ``pkg.mod`` would be top-level ``x``: outside the containing package."""
    assert resolve_import_from_module(_from("from ..x import f"), "pkg.mod") is None
    assert resolve_import_from_module(_from("from . import y"), "mod") is None
    assert resolve_import_from_module(_from("from .x import f"), "pkg.mod") == "pkg.x"
