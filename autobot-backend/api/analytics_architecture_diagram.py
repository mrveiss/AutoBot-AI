# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mermaid rendering for the architecture analyzer, edges derived from imports.

An edge ``A --> B`` is emitted only when a file in layer A has a static import
statement that resolves to a file in layer B, among the files the analyzer
already parsed (``FileAnalysis.imports`` / ``relative_imports``). Nothing is
inferred from the order of the layer list.

What it follows:
- ``import a.b`` / ``from a.b import c`` where the dotted path has at least two
  parts and matches exactly one analysed file by path suffix;
- relative imports (``from . import x``, ``from ..pkg import y``), resolved
  against the importing file's directory.

What it cannot see (so draws no edge for): calls, dynamic imports, registry
wiring, and runtime data paths (HTTP, Redis, ChromaDB, shared tables); single
part or ambiguous module names; third-party packages. No dependency data for a
layer means no edge, never a guessed one.
"""

import ast
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

from api.schemas_analytics import ArchitectureLayer

COMPONENTS_SHOWN = 5
TOP_PATTERNS_SHOWN = 5

Edge = Tuple[str, str]


def relative_import_targets(node: ast.ImportFrom) -> List[Tuple[int, str]]:
    """Return ``(level, dotted)`` candidates for one relative ``ImportFrom``."""
    base = node.module or ""
    targets = [(node.level, base)] if base else []
    for alias in node.names:
        targets.append((node.level, f"{base}.{alias.name}" if base else alias.name))
    return targets


def _module_parts(path: str) -> List[str]:
    parts = list(Path(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return parts


def _build_module_index(paths: Iterable[str]) -> Dict[str, Set[str]]:
    """Map every dotted path suffix of two or more parts to the files it names."""
    index: Dict[str, Set[str]] = defaultdict(set)
    for path in paths:
        parts = _module_parts(path)
        for i in range(len(parts) - 1):
            index[".".join(parts[i:])].add(path)
    return index


def _resolve_absolute(module: str, index: Dict[str, Set[str]]) -> str | None:
    """Return the one analysed file ``module`` names, or None if none or several."""
    files = index.get(module, ())
    return next(iter(files)) if len(files) == 1 else None


def _resolve_relative(source: str, level: int, dotted: str, known: Set[str]) -> str | None:
    """Resolve a relative import against ``source``'s directory, if it lands on an analysed file."""
    anchor = Path(source).parent
    for _ in range(level - 1):
        anchor = anchor.parent
    target = anchor.joinpath(*dotted.split(".")) if dotted else anchor
    for candidate in (str(target) + ".py", str(target / "__init__.py")):
        if candidate in known:
            return candidate
    return None


def _file_targets(analysis, index: Dict[str, Set[str]], known: Set[str]) -> Set[str]:
    """Analysed files that ``analysis`` imports."""
    found = {_resolve_absolute(m, index) for m in analysis.imports}
    found |= {_resolve_relative(analysis.file_path, lvl, mod, known) for lvl, mod in analysis.relative_imports}
    found.discard(None)
    found.discard(analysis.file_path)
    return found


def derive_layer_edges(file_analyses: Dict[str, object], layer_files: Dict[str, List[str]]) -> Set[Edge]:
    """Layer edges backed by at least one resolved import between their files."""
    known = set(file_analyses)
    index = _build_module_index(known)
    owners: Dict[str, List[str]] = defaultdict(list)
    for layer, files in layer_files.items():
        for path in files:
            owners[path].append(layer)
    edges: Set[Edge] = set()
    for layer, files in layer_files.items():
        for path in files:
            for target in _file_targets(file_analyses[path], index, known):
                edges.update((layer, other) for other in owners.get(target, ()) if other != layer)
    return edges


def _safe(name: str) -> str:
    return name.replace(" ", "_").replace("/", "_")


def _render_layer(layer: ArchitectureLayer) -> List[str]:
    safe = _safe(layer.name)
    lines = [f"    subgraph {safe}[{layer.name}]"]
    for i, component in enumerate(layer.components[:COMPONENTS_SHOWN]):
        lines.append(f"        {safe}_{i}[{component}]")
    hidden = len(layer.components) - COMPONENTS_SHOWN
    if hidden > 0:
        lines.append(f'        {safe}_more["+{hidden} more"]')
    lines.extend(["    end", ""])
    return lines


def render_mermaid(layers: List[ArchitectureLayer], edges: Set[Edge], pattern_counts: Dict[str, int]) -> str:
    """Render layers, import-derived edges (sorted, order independent) and pattern counts."""
    lines = ["graph TD", "    %% AutoBot Architecture Diagram", ""]
    for layer in layers:
        lines.extend(_render_layer(layer))
    shown = {layer.name for layer in layers}
    drawn = sorted((a, b) for a, b in edges if a in shown and b in shown)
    if drawn:
        lines.append("    %% Layer Dependencies (derived from resolved imports)")
        lines.extend(f"    {_safe(a)} --> {_safe(b)}" for a, b in drawn)
    lines.extend(["", "    %% Patterns Detected"])
    top = sorted(pattern_counts.items(), key=lambda x: x[1], reverse=True)[:TOP_PATTERNS_SHOWN]
    lines.extend(f"    %% {pattern}: {count} instances" for pattern, count in top)
    return "\n".join(lines)
