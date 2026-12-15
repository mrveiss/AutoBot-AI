# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every hook dispatch passes exactly what ``HOOK_REGISTRY`` declares, and every subscriber takes it (#23162).

``_require_declared_params`` (#20888) refuses, at registration, a callback that requires a parameter the
hook's declaration does not list. That check reads the DECLARATION, not the dispatcher: when the two drift,
a callback written against what the core really sends is refused and its plugin fails to load. That is what
happened to ``kb-event-plugin``: ``on_kb_search`` was declared ``{query, results}`` while
``notify_kb_search`` sends ``session_id, query, context_length``. ``on_tool_complete`` had drifted the same
way, unnoticed only because nothing subscribed to it.

This reads the source, not a running system: every ``call_hook(<hook>, **kwargs)`` in non-test backend,
shared and plugin code must pass a keyword set EQUAL to the declared params, and every
``register_hook(<hook>, self.<method>)`` must name a method whose required parameters are all declared.
Limits, stated: a hook named by a variable, or kwargs passed by ``**`` unpacking, cannot be read
statically, so either is reported as a violation rather than skipped. Whether a plugin actually loads on a
host is runtime evidence; the PR for #23162 carries it.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOOKS_FILE = "autobot_shared/plugin_sdk/hooks.py"
SCAN_ROOTS = ("autobot-backend", "autobot_shared", "plugins")


def declared_hooks(root: Path) -> tuple[dict[str, str], dict[str, frozenset[str]]]:
    """``(enum member -> hook name, hook name -> declared params)`` parsed from ``hooks.py`` under *root*."""
    path = root / HOOKS_FILE
    if not path.is_file():
        return {}, {}
    tree = parse_cache.parse(path.read_text(encoding="utf-8"))
    members: dict[str, str] = {}
    registry: dict[str, frozenset[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "Hook":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant):
                    members[stmt.targets[0].id] = stmt.value.value
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "HOOK_REGISTRY":
            for key, sig in zip(node.value.keys, node.value.values):
                params = sig.args[1]
                registry[members[key.value.attr]] = frozenset(k.value for k in params.keys)
    return members, registry


def hook_name(node: ast.expr, members: dict[str, str]) -> str | None:
    """The hook a ``Hook.X.value`` or string-literal argument names, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Attribute) and node.attr == "value" and isinstance(node.value, ast.Attribute):
        return members.get(node.value.attr)
    return None


def _calls(tree: ast.AST, method: str):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == method and node.args:
            yield node


def _required_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Named parameters with no default, ``self`` excluded -- what ``_require_declared_params`` checks."""
    positional = func.args.posonlyargs + func.args.args
    pos_required = positional[: len(positional) - len(func.args.defaults)]
    kw_required = [a for a, d in zip(func.args.kwonlyargs, func.args.kw_defaults) if d is None]
    return [a.arg for a in pos_required + kw_required if a.arg != "self"]


def _subscriber_calls(tree: ast.AST):
    """``(register_hook call, methods of its innermost enclosing class)``; a call outside any class gets ``{}``.

    Resolving per class, not per file, keeps two classes that share a method name from borrowing each other's.
    """
    owner: dict[ast.Call, ast.ClassDef] = {}
    for cls in ast.walk(tree):  # breadth-first: an inner class is visited after, and overwrites, its outer one
        if isinstance(cls, ast.ClassDef):
            owner.update((call, cls) for call in _calls(cls, "register_hook"))
    for call in _calls(tree, "register_hook"):
        body = owner[call].body if call in owner else []
        yield call, {n.name: n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def scan_source(text: str, rel: str, members: dict[str, str], registry: dict[str, frozenset[str]]):
    """``(dispatch sites, subscriber sites, violations)`` for one file's source."""
    tree = parse_cache.parse(text)
    dispatches, subscribers, violations = [], [], []
    for call in _calls(tree, "call_hook"):
        where, name = f"{rel}:{call.lineno}", hook_name(call.args[0], members)
        dispatches.append(where)
        if name not in registry:
            violations.append(f"{where}: dispatches {ast.unparse(call.args[0])}, not a declared hook")
            continue
        sent = {k.arg for k in call.keywords}
        if None in sent:
            violations.append(f"{where}: {name} kwargs passed by ** unpacking cannot be checked")
        elif sent != registry[name]:
            violations.append(f"{where}: {name} sends {sorted(sent)}, declared {sorted(registry[name])}")
    for call, methods in _subscriber_calls(tree):
        where, name = f"{rel}:{call.lineno}", hook_name(call.args[0], members)
        callback = call.args[1] if len(call.args) > 1 else None
        target = methods.get(getattr(callback, "attr", ""))
        subscribers.append(where)
        if name not in registry or target is None:
            violations.append(f"{where}: subscriber to {name} cannot be resolved statically")
            continue
        undeclared = [p for p in _required_params(target) if p not in registry[name]]
        if undeclared:
            violations.append(f"{where}: {target.name} requires {undeclared}, {name} declares {sorted(registry[name])}")
    return dispatches, subscribers, violations


def _source_files(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *(f"{r}/*.py" for r in SCAN_ROOTS))
    except EmptyEnumeration:
        return []
    return sorted(p for p in paths if not is_test_filename(p) and _mentions_hooks(_read(root, p)))


def _mentions_hooks(text: str) -> bool:
    return "call_hook(" in text or "register_hook(" in text


def _read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def _sites(root: Path, kind: int) -> list[str]:
    members, registry = declared_hooks(root)
    found: list[str] = []
    for rel in _source_files(root):
        found += scan_source(_read(root, rel), rel, members, registry)[kind]
    return found


#: 9 dispatch sites on 2026-12-14: seven in autobot-backend/chat_workflow (agentic_rag_hooks, graph,
#: graph_hooks x3, graph_tool_dispatch x2) and on_startup/on_shutdown in plugin_manager.
DISPATCHES = declare(
    "hook-dispatch-sites-23162",
    discover=lambda root: _sites(root, 0),
    what="non-test call_hook dispatch sites",
    floor=9,
    growth=5,
    roots=("autobot-backend", "autobot_shared"),
)
#: 6 subscriber registrations on 2026-12-14: kb-event-plugin x3 and logger-plugin x3.
SUBSCRIBERS = declare(
    "hook-subscriber-sites-23162",
    discover=lambda root: _sites(root, 1),
    what="non-test register_hook subscriber sites",
    floor=6,
    growth=5,
    roots=("plugins",),
)


def test_every_dispatch_and_subscriber_matches_the_declared_signature():
    root = repo_root()
    members, registry = declared_hooks(root)
    files = _source_files(root)
    violations: list[str] = []
    for rel in files:
        violations += scan_source(_read(root, rel), rel, members, registry)[2]
    DISPATCHES.examined(root)
    SUBSCRIBERS.examined(root)
    assert not violations, "hook calls that disagree with HOOK_REGISTRY (#23162):\n  " + "\n  ".join(violations)


_FIXTURE_MEMBERS = {"ON_KB_SEARCH": "on_kb_search"}
_FIXTURE_REGISTRY = {"on_kb_search": frozenset({"session_id", "query", "context_length"})}


def _fixture_violations(source: str) -> list[str]:
    return scan_source(source, "fixture.py", _FIXTURE_MEMBERS, _FIXTURE_REGISTRY)[2]


def test_control_a_dispatch_sending_other_kwargs_than_declared_is_reported():
    bad = "await r.call_hook(Hook.ON_KB_SEARCH.value, query=q, results=r)\n"
    good = "await r.call_hook(Hook.ON_KB_SEARCH.value, session_id=s, query=q, context_length=n)\n"
    assert _fixture_violations(bad) and not _fixture_violations(good)


def test_control_unreadable_dispatches_are_reported_not_skipped():
    assert _fixture_violations("await r.call_hook(name, query=q)\n")
    assert _fixture_violations("await r.call_hook('on_kb_search', **kw)\n")


def test_control_a_subscriber_requiring_an_undeclared_param_is_reported():
    template = "class P:\n    def init(self):\n        r.register_hook(Hook.ON_KB_SEARCH.value, self.cb)\n    {cb}\n"
    bad = template.format(cb="async def cb(self, *, results, **_): ...")
    good = template.format(cb="async def cb(self, *, query, extra=0, **_): ...")
    assert _fixture_violations(bad) and not _fixture_violations(good)


def test_control_a_callback_resolves_in_its_own_class_not_a_namesake():
    source = (
        "class Good:\n    def init(self):\n        r.register_hook(Hook.ON_KB_SEARCH.value, self.cb)\n"
        "    async def cb(self, *, query, **_): ...\n"
        "class Bad:\n    def init(self):\n        r.register_hook(Hook.ON_KB_SEARCH.value, self.cb)\n"
        "    async def cb(self, *, results, **_): ...\n"
    )
    violations = _fixture_violations(source)
    assert len(violations) == 1 and "fixture.py:7" in violations[0], violations


def test_witness_the_pre_fix_declaration_is_caught_on_the_real_dispatcher_and_plugin():
    """The guard would have refused the state that broke kb-event-plugin on a host (#23162)."""
    root = repo_root()
    members, registry = declared_hooks(root)
    stale = {**registry, "on_kb_search": frozenset({"query", "results"})}
    caught = []
    for rel in ("autobot-backend/chat_workflow/agentic_rag_hooks.py", "plugins/core-plugins/kb-event-plugin/main.py"):
        caught += [v for v in scan_source(_read(root, rel), rel, members, stale)[2] if "on_kb_search" in v]
    assert len(caught) == 2, caught
