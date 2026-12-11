# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Double-load anti-pattern detector (#22946).

A module that executes twice in one process runs its import-time side effects twice. For a heavy library
that is not just slow: a first import that fails part-way leaves nothing in ``sys.modules``, so the next
importer re-runs the half-finished initialisation and dies somewhere else (torch's
``Artifact of type=precompile already registered``). This detector finds the static shapes that cause it:

* ``retry_after_failed_import`` -- an import inside ``try`` whose module is imported again in a handler or
  later in the same block.
* ``module_re_execution`` -- ``del sys.modules[...]`` / ``sys.modules.pop`` / ``importlib.reload``.
* ``two_import_names`` -- a file that puts its own directory on ``sys.path`` (so its siblings import under a
  second name),
* ``eager_heavy_import`` -- a heavy library imported at module level when a lazy loader exists (lower severity).

A deliberate reload or ``sys.modules`` drop is marked ``# double-load: ok (<reason>)`` (a real comment, with a
reason) on the flagged line; only ``module_re_execution`` honours it, and it is the documented exception, not a
baseline. The runtime half lives in ``repo_tests/_import_once_hook.py``.
"""

import ast
import re
import tokenize
from typing import Iterator, List, Optional, Sequence, Tuple

from autobot_shared.logging_manager import get_logger

from ..models import AntiPatternResult
from ..severity_utils import get_double_load_severity
from ..types import AntiPatternType

#: Libraries whose import is expensive or stateful; ``llm_shared.torch_loader`` is the lazy alternative.
HEAVY_LIBRARIES = frozenset(
    {
        "torch", "torchvision", "torchaudio", "transformers", "sentence_transformers", "open_clip",
        "cv2", "onnxruntime", "librosa", "pyannote", "vllm", "faiss", "chromadb", "tensorflow", "whisper", "diskann",
    }
)  # fmt: skip

RETRY = "retry_after_failed_import"
RE_EXEC = "module_re_execution"
TWO_NAMES = "two_import_names"
EAGER = "eager_heavy_import"

logger = get_logger(__name__)

_Site = Tuple[int, str]
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _imports_in(nodes: Sequence[ast.stmt], *, into_defs: bool = False) -> Iterator[_Site]:
    """``(line, dotted module)`` for each import under *nodes*; function bodies only with ``into_defs``."""
    todo: List[ast.AST] = list(nodes)
    while todo:
        node = todo.pop(0)
        if isinstance(node, _DEFS) and not into_defs:
            continue
        if isinstance(node, ast.Import):
            yield from ((node.lineno, a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module
        todo[:0] = list(ast.iter_child_nodes(node))


def _under_type_checking(node: ast.If) -> bool:
    return "TYPE_CHECKING" in ast.unparse(node.test)


def _module_level_imports(body: Sequence[ast.stmt]) -> Iterator[_Site]:
    """Imports that run when the module is imported (not defs, not ``if TYPE_CHECKING``)."""
    for stmt in body:
        if isinstance(stmt, ast.If) and _under_type_checking(stmt):
            yield from _module_level_imports(stmt.orelse)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            yield from _imports_in([stmt])
        elif isinstance(stmt, (ast.Try, ast.If, ast.With, ast.For, ast.While)):
            yield from _module_level_imports(_child_blocks(stmt))


def _child_blocks(stmt: ast.stmt) -> List[ast.stmt]:
    blocks: List[ast.stmt] = []
    for name in ("body", "orelse", "finalbody"):
        blocks.extend(getattr(stmt, name, []))
    for handler in getattr(stmt, "handlers", []):
        blocks.extend(handler.body)
    return blocks


def _blocks(tree: ast.AST) -> Iterator[Sequence[ast.stmt]]:
    """Every statement list in the tree, so a ``try`` is seen with the statements that follow it."""
    for node in ast.walk(tree):
        for name in ("body", "orelse", "finalbody"):
            block = getattr(node, name, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield block
        for handler in getattr(node, "handlers", []):
            yield handler.body


class DoubleLoadDetector:
    """Static detector for code that can execute a module twice in one process."""

    def detect_file_level(
        self, tree: ast.AST, file_path: str, lines: Optional[List[str]] = None
    ) -> List[AntiPatternResult]:
        """Every double-load rule for one parsed file; sites marked ``# double-load: ok`` are skipped."""
        found = [
            *self.detect_retries(tree, file_path),
            *self.detect_re_execution(tree, file_path),
            *self.detect_two_names(tree, file_path),
            *self.detect_eager_heavy(tree, file_path),
        ]
        if lines is None:
            return found
        comments = _comments(lines)
        return [f for f in found if not _allowed(f, comments)]

    def detect_retries(self, tree: ast.AST, file_path: str) -> List[AntiPatternResult]:
        """An import in ``try`` followed by the same module imported again in a handler or later in the block."""
        out: List[AntiPatternResult] = []
        for block in _blocks(tree):
            for index, stmt in enumerate(block):
                if isinstance(stmt, ast.Try):
                    out.extend(self._retries_of(stmt, block[index + 1 :], file_path))
        return out

    def _retries_of(self, stmt: ast.Try, later: Sequence[ast.stmt], file_path: str) -> List[AntiPatternResult]:
        """Imports that are direct statements of the ``try`` body, imported again on the failure path."""
        again = list(_imports_in([s for h in stmt.handlers for s in h.body]))
        if all(not _ends_the_flow(h.body) for h in stmt.handlers):
            again += list(_imports_in(later))
        out = []
        for line, module in _imports_in([s for s in stmt.body if isinstance(s, (ast.Import, ast.ImportFrom))]):
            for second_line, second in again:
                if second == module:
                    out.append(_result(RETRY, file_path, module, [(line, module), (second_line, second)]))
                    break
        return out

    def detect_re_execution(self, tree: ast.AST, file_path: str) -> List[AntiPatternResult]:
        """``del sys.modules[x]``, ``sys.modules.pop(x)`` and ``importlib.reload(x)``."""
        out = []
        for node in ast.walk(tree):
            what = _re_execution(node)
            if what:
                out.append(_result(RE_EXEC, file_path, what, [(node.lineno, what)]))
        return out

    def detect_two_names(self, tree: ast.AST, file_path: str) -> List[AntiPatternResult]:
        """A ``sys.path`` insert derived from ``__file__``: its siblings become importable under a second name."""
        out = []
        for node in ast.walk(tree):
            if _puts_own_dir_on_path(node):
                out.append(_result(TWO_NAMES, file_path, "sys.path", [(node.lineno, "sys.path <- own directory")]))
        return out

    def detect_eager_heavy(self, tree: ast.AST, file_path: str) -> List[AntiPatternResult]:
        """A heavy library imported when the module is: use ``llm_shared.torch_loader`` instead."""
        body = getattr(tree, "body", [])
        return [
            _result(EAGER, file_path, module, [(line, module)])
            for line, module in _module_level_imports(body)
            if module.split(".")[0] in HEAVY_LIBRARIES
        ]


def _ends_the_flow(body: Sequence[ast.stmt]) -> bool:
    """True when a handler leaves the block (return/raise/continue/break): what follows is not a retry."""
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _re_execution(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Delete):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and ast.unparse(target.value) == "sys.modules":
                return "del sys.modules[...]"
    if isinstance(node, ast.Call):
        func = ast.unparse(node.func)
        if func in ("sys.modules.pop", "importlib.reload", "reload"):
            return func
    return None


def _puts_own_dir_on_path(node: ast.AST) -> bool:
    """``sys.path.insert/append`` of the file's OWN directory: one ``dirname``/``.parent`` hop from ``__file__``.

    Two or more hops reach the project root, which is already on the path under the one canonical name.
    """
    if not isinstance(node, ast.Call) or ast.unparse(node.func) not in ("sys.path.insert", "sys.path.append"):
        return False
    text = ast.unparse(node)
    hops = text.count("dirname(") + text.count(".parent") + text.count("..")
    return "__file__" in text and hops == 1


_MARKER = re.compile(r"#\s*double-load:\s*ok\s*\(\s*\S.*\)")


def _comments(lines: List[str]) -> dict:
    """``{line number: comment text}`` from real COMMENT tokens, so a string literal never counts as a marker.

    Fails closed: source that cannot be tokenized yields the comments read so far (none after the error), so no
    marker is honoured and the finding stays reported. The failure is logged at debug.
    """
    out: dict = {}
    try:
        for tok in tokenize.generate_tokens(iter([line + "\n" for line in lines]).__next__):
            if tok.type == tokenize.COMMENT:
                out[tok.start[0]] = tok.string
    except (tokenize.TokenError, IndentationError, StopIteration) as exc:
        logger.debug("double-load: cannot tokenize for markers, none honoured: %s", exc)
    return out


def _allowed(finding: AntiPatternResult, comments: dict) -> bool:
    """Only a deliberate reload or ``sys.modules`` drop may be excused: ``# double-load: ok (<reason>)``.

    A retried import or a second import name is never excusable, so the marker is ignored for those rules.
    """
    if finding.metrics["rule"] != RE_EXEC:
        return False
    return all(_MARKER.search(comments.get(s["line"], "")) for s in finding.metrics["sites"])


_DESCRIPTIONS = {
    RETRY: "{name} is imported again after a try/except import: a failed first import is re-run",
    RE_EXEC: "{name} re-executes modules in one process",
    TWO_NAMES: "{name} is importable under two names, so its module-level code can run twice",
    EAGER: "{name} is a heavy library imported when this module is: use llm_shared.torch_loader",
}
_SUGGESTIONS = {
    RETRY: "Import once through llm_shared.torch_loader (LazyAttr): it records the first failure, never re-runs it",
    RE_EXEC: "Keep one module identity; if reload is the feature, mark the line '# double-load: ok (reason)'",
    TWO_NAMES: "Import it under one dotted name from one sys.path root",
    EAGER: "Resolve it on first use with LazyAttr / lazy_torch / modules_available",
}


def _result(rule: str, file_path: str, name: str, sites: List[_Site]) -> AntiPatternResult:
    where = " and ".join(f"{file_path}:{line}" for line, _ in sites)
    return AntiPatternResult(
        pattern_type=AntiPatternType.DOUBLE_LOAD,
        severity=get_double_load_severity(rule),
        file_path=file_path,
        line_number=sites[0][0],
        entity_name=name,
        description=f"{_DESCRIPTIONS[rule].format(name=name)} ({where})",
        suggestion=_SUGGESTIONS[rule],
        metrics={"rule": rule, "sites": [{"line": line, "what": what} for line, what in sites]},
    )
