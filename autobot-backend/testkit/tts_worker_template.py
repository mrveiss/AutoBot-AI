# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load the TTS worker's OWN code out of its ansible template, so tests exercise it (#21363).

The worker is ``tts-worker.py.j2``, which is not importable: it needs ``torch``, ``fastapi`` and a model, and
carries ``{{ jinja }}`` values. The tests used to carry hand-copied re-implementations of its helpers, so they
passed while the deployed code differed. This renders the template with the role's own defaults and executes
ONLY the top-level definitions a test asks for (plus the top-level names they reference), so there is no second
definition of any helper or constant in a test. The model is never loaded: nothing outside the requested closure
runs, and the heavy modules a closure touches are handed in as stubs by the caller.
"""

from __future__ import annotations

import ast
from types import ModuleType
from typing import Any, Callable

import jinja2
import yaml

from autobot_shared.paths import project_root

_ROLE = project_root() / "autobot-slm-backend" / "ansible" / "roles" / "tts-worker"
_TEMPLATE = _ROLE / "templates" / "tts-worker.py.j2"
_DEFAULTS = _ROLE / "defaults" / "main.yml"


def _load_role_module(name: str) -> ModuleType:
    """A fresh copy of a module the role deploys beside the worker.

    Compiled from its source, not imported: an import writes bytecode into the role's ``files`` directory.
    """
    path = _ROLE / "files" / f"{name}.py"
    module = ModuleType(name)
    module.__file__ = str(path)
    code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
    # Runs our own repo file, never untrusted input.
    exec(code, module.__dict__)  # nosec B102
    return module


def load_tts_device() -> ModuleType:
    """The worker's device module; it needs no torch to load (#13766)."""
    return _load_role_module("tts_device")


def load_tts_stretch() -> ModuleType:
    """The worker's speaking-rate module (#23136); numpy only."""
    return _load_role_module("tts_stretch")


def load_tts_recent_voices() -> ModuleType:
    """The worker's list of lately used voices (#21365); standard library only."""
    return _load_role_module("tts_recent_voices")


def render_template(transform: Callable[[str], str] | None = None) -> str:
    """The template rendered with the role's literal defaults; *transform* edits the source first."""
    defaults = yaml.safe_load(_DEFAULTS.read_text(encoding="utf-8"))
    source = _TEMPLATE.read_text(encoding="utf-8")
    if transform is not None:
        source = transform(source)
    # Renders Python source, not HTML: autoescaping would corrupt it.
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)  # nosec B701
    return env.from_string(source).render(**defaults)


def _bound_names(node: ast.stmt) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {t.id for t in node.targets if isinstance(t, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {(a.asname or a.name).split(".")[0] for a in node.names}
    return set()


def _loaded_names(node: ast.stmt) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _closure(tree: ast.Module, wanted: set[str], provided: set[str]) -> list[ast.stmt]:
    """Top-level statements defining *wanted* and, transitively, every top-level name they read.

    The walk reads every name in a statement, decorators included, so a requested helper must be an
    undecorated module-level definition: a decorated one drags in its decorator's objects (``app``, route
    helpers) and the closure then needs them provided or fails. Decorators are not skipped, because exec'ing
    the definition still evaluates them.
    """
    by_name: dict[str, ast.stmt] = {}
    for node in tree.body:
        for name in _bound_names(node):
            by_name.setdefault(name, node)
    missing = wanted - by_name.keys()
    if missing:
        raise KeyError(f"not defined at the top level of the worker template: {sorted(missing)}")
    chosen: dict[int, ast.stmt] = {}
    pending = list(wanted)
    while pending:
        name = pending.pop()
        node = by_name.get(name)
        if node is None or name in provided or id(node) in chosen:
            continue
        chosen[id(node)] = node
        pending.extend(_loaded_names(node))
    return sorted(chosen.values(), key=lambda n: n.lineno)


def load_tts_worker_template(
    names: set[str] | list[str], *, provide: dict[str, Any] | None = None, transform: Callable[[str], str] | None = None
) -> dict[str, Any]:
    """Execute the template's definitions of *names*; returns the namespace they were defined in.

    *provide* seeds the namespace with stand-ins for heavy dependencies (``torch``, ``_model``...). A provided
    name is never taken from the template, so only EXTERNAL things are faked, never a helper under test.
    """
    provided = dict(provide or {})
    provided.setdefault("tts_device", load_tts_device())  # the worker's own sibling module, never a fake of it
    provided.setdefault("tts_stretch", load_tts_stretch())
    provided.setdefault("tts_recent_voices", load_tts_recent_voices())
    tree = ast.parse(render_template(transform))
    body = [n for n in _closure(tree, set(names), set(provided)) if not (_bound_names(n) & set(provided))]
    namespace: dict[str, Any] = {"__name__": "tts_worker_template", **provided}
    code = compile(ast.Module(body=body, type_ignores=[]), str(_TEMPLATE), "exec")
    # Runs our own repo template, never untrusted input.
    exec(code, namespace)  # nosec B102
    return namespace


def loader_with_edit(old: str, new: str) -> Callable[..., dict[str, Any]]:
    """A stand-in for :func:`load_tts_worker_template` that loads the template with *old* replaced by *new*.

    For a test that shows a check failing on a changed helper (#21363).
    """

    def load(names, *, provide=None, transform=None):
        return load_tts_worker_template(names, provide=provide, transform=lambda source: source.replace(old, new))

    return load
