# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Dependency Analyzer Module

Analyzes and extracts dependencies between components.
Extracted from ArchitecturalPatternAnalyzer as part of Issue #394.
"""

import ast
from typing import AbstractSet, Dict, List, Mapping

from autobot_shared.code_graph import import_from_targets, resolve_import_from_module

# Module-level tuple for function/class types
_FUNC_OR_CLASS_TYPES = (ast.FunctionDef, ast.ClassDef)


def _submodule_targets(
    node: ast.ImportFrom,
    module_path: str | None,
    known_modules: AbstractSet[str],
    package_bindings: Mapping[str, AbstractSet[str]],
) -> List[str]:
    """``from pkg import sub`` also executes ``pkg.sub`` when Python must load it as a submodule (#17586).

    ``import_from_targets`` yields only ``pkg`` for that form, so a cycle that runs through the
    submodule was invisible. A name that is not in ``known_modules`` is an attribute of ``pkg`` and
    adds nothing. Neither does a name ``pkg/__init__`` binds itself (``package_bindings``): Python
    reads that attribute and never loads ``pkg/sub.py``. ``from . import x`` has no ``module``;
    ``import_from_targets`` already names the submodule there.
    """
    base = resolve_import_from_module(node, module_path)
    if base is None or not node.module:
        return []
    bound = package_bindings.get(base, ())
    return [
        f"{base}.{a.name}"
        for a in node.names
        if a.name != "*" and f"{base}.{a.name}" in known_modules and a.name not in bound
    ]


class ComponentDependencyAnalyzer:
    """
    Analyzer for component dependencies.

    Extracts and analyzes dependencies from AST nodes.

    Example:
        >>> analyzer = ComponentDependencyAnalyzer()
        >>> deps = analyzer.extract_class_dependencies(class_node, content)
    """

    def extract_module_dependencies(
        self,
        tree: ast.AST,
        module_path: str | None = None,
        known_modules: AbstractSet[str] | None = None,
        package_bindings: Mapping[str, AbstractSet[str]] | None = None,
    ) -> List[str]:
        """
        Extract module-level dependencies from imports.

        Relative imports resolve against ``module_path`` (the importing file's
        dotted path, ``pkg.mod`` or ``pkg.__init__``) so ``from .x import y``
        never collides with an unrelated top-level ``x`` (#17583). Without a
        ``module_path`` a relative import is skipped rather than guessed.

        Args:
            tree: AST module tree
            module_path: Dotted path of the module being analysed
            known_modules: Dotted names of every module and package that exists. When given,
                ``from pkg import sub`` also yields ``pkg.sub`` for each name that is one of them (#17586).
            package_bindings: Package dotted name -> names its ``__init__`` binds at module level;
                such a name is an attribute, so no ``pkg.sub`` edge is added for it (#17586).

        Returns:
            List of module dependency names
        """
        dependencies = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                dependencies.extend([alias.name for alias in node.names])
            elif isinstance(node, ast.ImportFrom):
                dependencies.extend(import_from_targets(node, module_path))
                if known_modules:
                    dependencies.extend(_submodule_targets(node, module_path, known_modules, package_bindings or {}))
        return dependencies

    def extract_public_interfaces(self, tree: ast.AST) -> List[str]:
        """
        Extract public functions/classes as interfaces.

        Args:
            tree: AST module tree

        Returns:
            List of public interface names
        """
        return [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, _FUNC_OR_CLASS_TYPES) and not node.name.startswith("_")
        ]

    def extract_class_dependencies(self, node: ast.ClassDef, content: str) -> List[str]:
        """
        Extract dependencies for a class.

        Args:
            node: AST ClassDef node
            content: Source code content

        Returns:
            List of dependency names
        """
        dependencies = []

        # Base classes
        dependencies.extend(self._extract_base_class_dependencies(node))

        # Method calls and attribute access
        dependencies.extend(self._extract_call_dependencies(node))

        return list(set(dependencies))

    def _extract_base_class_dependencies(self, node: ast.ClassDef) -> List[str]:
        """Extract base class dependencies."""
        return [base.id for base in node.bases if isinstance(base, ast.Name)]

    def _extract_call_dependencies(self, node: ast.AST) -> List[str]:
        """Extract dependencies from function/method calls."""
        dependencies = []
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue

            if isinstance(child.func, ast.Name):
                dependencies.append(child.func.id)
            elif isinstance(child.func, ast.Attribute) and isinstance(child.func.value, ast.Name):
                dependencies.append(child.func.value.id)

        return dependencies

    def extract_function_dependencies(self, node: ast.FunctionDef, content: str) -> List[str]:
        """
        Extract dependencies for a function.

        Args:
            node: AST FunctionDef node
            content: Source code content

        Returns:
            List of dependency names
        """
        return list(set(self._extract_call_dependencies(node)))

    def detect_circular_dependencies(self, dependencies: Dict[str, List[str]]) -> List[str]:
        """
        Detect circular dependencies using DFS.

        Args:
            dependencies: Mapping of component names to their dependencies

        Returns:
            List of component names involved in circular dependencies
        """
        visited = set()
        rec_stack = set()
        circular = []

        def dfs(node):
            if node in rec_stack:
                return True
            if node in visited:
                return False

            visited.add(node)
            rec_stack.add(node)

            for neighbor in dependencies.get(node, []):
                if neighbor in dependencies and dfs(neighbor):
                    circular.append(node)
                    return True

            rec_stack.remove(node)
            return False

        for node in dependencies:
            if node not in visited:
                dfs(node)

        return circular


__all__ = ["ComponentDependencyAnalyzer"]
