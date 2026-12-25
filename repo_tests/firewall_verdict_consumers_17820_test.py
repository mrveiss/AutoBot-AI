# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every reader of a firewall verdict's ``.blocked`` reads ``.escalated`` in the same condition (#17820).

It also turns the verdict into a value through ``apply_verdict``, so that no caller keeps the original after
QUARANTINE (#23706); ``repo_tests/_firewall_verdict_application.py`` states what that rule catches and misses.

An escalated verdict has ``blocked=False``, so a caller testing ``blocked`` alone carries on with content
the firewall withheld. Scanned: tracked Python under ``autobot-backend``, ``autobot-slm-backend`` and
``autobot_shared``, without test files (``is_test_filename``, or a ``/tests/`` directory).

Followed, within one function (nested ones included) or module-level code:

* a name or ``a.b`` chain assigned (``=``, annotated, ``:=``) from ``.inspect(...)`` on a firewall, meaning
  its constructor, a name assigned from one or annotated ``ContentFirewall``, or any ``source=ContentSource.X``;
* one assigned from a call, by name, to a module-level function annotated ``-> FirewallVerdict``;
* one assigned from ``self.m(...)`` or ``cls.m(...)`` where a class in the same file annotates ``m`` that way;
* a parameter annotated ``FirewallVerdict``, and ``.blocked`` read straight off such a call.

Not followed: aliases (``w = v``) and tuple unpacking; a verdict stored in one function and read in another
(``self.x``); a wrapper without the annotation; a verdict-returning method called on another object or
inherited from another file; a verdict passed to an unannotated parameter, kept in a container or read with
``getattr``; and gates on ``.action`` (such as ``== FirewallAction.BLOCK``), which this does not check.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Callable, Iterator

import pytest
from repo_tests._firewall_verdict_application import assignments, call_name, chain_name, file_imports, kept
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_FIREWALL_MODULE = "autobot-backend/security/content_firewall.py"
_CONSTRUCTORS = frozenset({"get_content_firewall", "ContentFirewall"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Consumer functions outside the firewall module today; fewer means the scan lost sight of one.
_MIN_CONSUMERS = 7


def _annotated(node: ast.AST | None, name: str) -> bool:
    return node is not None and name in ast.unparse(node)


def verdict_functions(source: str) -> set[str]:
    """Module-level functions annotated as returning a ``FirewallVerdict``."""
    body = parse_cache.parse(source).body
    return {n.name for n in body if isinstance(n, _FUNCTIONS) and _annotated(n.returns, "FirewallVerdict")}


def verdict_methods(tree: ast.Module) -> set[str]:
    """``self.m`` / ``cls.m`` for methods of this file annotated as returning a ``FirewallVerdict``.

    Only through ``self``/``cls``, so a common method name elsewhere is not a producer. ``inspect`` is left
    to the receiver rule, or every ``.inspect()`` call would match.
    """
    methods = (n for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for n in c.body if isinstance(n, _FUNCTIONS))
    names = {n.name for n in methods if n.name != "inspect" and _annotated(n.returns, "FirewallVerdict")}
    return {f"{receiver}.{name}" for receiver in ("self", "cls") for name in names}


def _firewall_handles(tree: ast.Module) -> set[str]:
    """Names that hold a firewall: assigned from its constructors, or annotated as one."""
    nodes = list(ast.walk(tree))
    held = {name for name, value in assignments(nodes) if call_name(value) in _CONSTRUCTORS}
    return held | {n.arg for n in nodes if isinstance(n, ast.arg) and _annotated(n.annotation, "ContentFirewall")}


def _returns_verdict(node: ast.AST, handles: set[str], producers: set[str], methods: set[str]) -> bool:
    node = node.value if isinstance(node, ast.Await) else node
    if not isinstance(node, ast.Call):
        return False
    if call_name(node) in producers or chain_name(node.func) in methods:
        return True
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "inspect"):
        return False
    receiver = node.func.value
    by_source = any(k.arg == "source" and chain_name(k.value).startswith("ContentSource.") for k in node.keywords)
    return by_source or call_name(receiver) in _CONSTRUCTORS or chain_name(receiver) in handles


def _covered(nodes: list[ast.AST]) -> set[int]:
    """``.blocked`` reads joined to ``.escalated``: ``a or b``, or its negation ``not a and not b``."""
    covered: set[int] = set()
    for node in (n for n in nodes if isinstance(n, ast.BoolOp)):
        negated = isinstance(node.op, ast.And)
        terms: dict[str, ast.AST] = {}
        for value in node.values:
            is_not = isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.Not)
            if is_not == negated:
                operand = value.operand if is_not else value
                terms[chain_name(operand)] = operand
        covered |= {
            id(term)
            for name, term in terms.items()
            if name.endswith(".blocked") and f"{name[: -len('.blocked')]}.escalated" in terms
        }
    return covered


def _own_nodes(tree: ast.Module) -> list[ast.AST]:
    """Module-level code, without the bodies of its functions."""
    found, pending = [], list(tree.body)
    while pending:
        node = pending.pop()
        if not isinstance(node, _FUNCTIONS):
            found.append(node)
            pending.extend(ast.iter_child_nodes(node))
    return found


def _scopes(tree: ast.Module, producers: set[str]) -> Iterator[tuple[str, list[ast.AST], set[str], Callable]]:
    """``(name, nodes, verdict names, is_verdict_call)`` for module-level code and every function."""
    handles, methods = _firewall_handles(tree), verdict_methods(tree)

    def is_call(node: ast.AST) -> bool:
        return _returns_verdict(node, handles, producers, methods)

    scopes = [("<module>", _own_nodes(tree), [])]
    scopes += [(f.name, list(ast.walk(f)), ast.walk(f.args)) for f in ast.walk(tree) if isinstance(f, _FUNCTIONS)]
    for scope, nodes, params in scopes:
        verdicts = {n for n, value in assignments(nodes) if is_call(value)}
        verdicts |= {a.arg for a in params if isinstance(a, ast.arg) and _annotated(a.annotation, "FirewallVerdict")}
        yield scope, nodes, verdicts, is_call


def scan(source: str, producers: set[str]) -> tuple[set[str], set[tuple[str, int]]]:
    """``(consumers, violations)``: scopes reading a verdict's ``.blocked``, and those without ``.escalated``."""
    consumers: set[str] = set()
    violations: set[tuple[str, int]] = set()
    for scope, nodes, verdicts, is_call in _scopes(parse_cache.parse(source), producers):
        covered = _covered(nodes)
        for node in nodes:
            if not (isinstance(node, ast.Attribute) and node.attr == "blocked"):
                continue
            if chain_name(node.value) in verdicts or is_call(node.value):
                consumers.add(scope)
                if id(node) not in covered:
                    violations.add((scope, node.lineno))
    return consumers, violations


def scan_application(source: str, producers: set[str]) -> set[tuple[str, int, str]]:
    """``(scope, line, why)`` for each way a scope can let the original through after QUARANTINE (#23706)."""
    tree = parse_cache.parse(source)
    modules = file_imports(tree)
    return {
        (scope, *found)
        for scope, nodes, verdicts, is_call in _scopes(tree, producers)
        for found in kept(nodes, verdicts, is_call, modules)
    }


@functools.lru_cache(maxsize=1)
def _tree_scan() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    root: Path = repo_root()
    sources = {
        rel: (root / rel).read_text(encoding="utf-8")
        for rel in tracked_paths(root, *_ROOTS)
        if rel.endswith(".py") and not is_test_filename(rel) and "/tests/" not in rel
    }
    producers: set[str] = set()
    for source in sources.values():
        if "FirewallVerdict" in source:
            producers |= verdict_functions(source)
    markers = {"FirewallVerdict", "ContentFirewall", "ContentSource", "content_firewall", *producers}
    consumers, violations, unapplied = [], [], []
    for rel, source in sources.items():
        if any(marker in source for marker in markers):
            found, bad = scan(source, producers)
            consumers += [f"{rel}::{name}" for name in found]
            violations += [f"{rel}:{line} ({name})" for name, line in bad]
            if rel != _FIREWALL_MODULE:  # it is what applies a verdict
                found = scan_application(source, producers)
                unapplied += [f"{rel}:{line} ({name}: {why})" for name, line, why in found]
    return tuple(sorted(consumers)), tuple(sorted(violations)), tuple(sorted(unapplied))


_CALL = "async def f(t):\n    v = await get_content_firewall().inspect(t)\n"


@pytest.mark.parametrize(
    "condition", ["v.blocked or v.escalated", "v.escalated or v.blocked", "not v.blocked and not v.escalated"]
)
def test_a_consumer_reading_both_passes(condition: str) -> None:
    assert scan(f"{_CALL}    if {condition}:\n        return ''\n", set()) == ({"f"}, set())


@pytest.mark.parametrize("condition", ["v.blocked", "not v.blocked", "v.blocked and v.escalated", "v.blocked or x"])
def test_a_consumer_reading_only_blocked_fails(condition: str) -> None:
    assert scan(f"{_CALL}    if {condition}:\n        return ''\n", set()) == ({"f"}, {("f", 3)})


@pytest.mark.parametrize(
    "source",
    [
        "async def f(t):\n    v = await inspect_rag_context(t)\n    return v.blocked\n",
        "def f(v: FirewallVerdict):\n    return v.blocked\n",
        "async def f(t):\n    fw = get_content_firewall()\n    v = await fw.inspect(t)\n    return v.blocked\n",
        "async def f(self, t):\n    v = await self.w.inspect(t, source=ContentSource.WEB)\n    return v.blocked\n",
        "async def f(t):\n    return (await get_content_firewall().inspect(t)).blocked\n",
    ],
)
def test_every_way_of_obtaining_a_verdict_is_followed(source: str) -> None:
    consumers, violations = scan(source, {"inspect_rag_context"})
    assert consumers == {"f"} and violations


_METHOD = "class A:\n    async def {name}(self, t) -> FirewallVerdict: ...\n    async def f(self, t):\n"


@pytest.mark.parametrize("receiver", ["self", "cls"])
def test_an_annotated_method_is_a_producer(receiver: str) -> None:
    body = f"        v = await {receiver}._check(t)\n        return v.blocked\n"
    assert scan(_METHOD.format(name="_check") + body, set()) == ({"f"}, {("f", 5)})


@pytest.mark.parametrize(("name", "call"), [("_check", "other._check(t)"), ("inspect", "self.inspect(t)")])
def test_a_shared_method_name_does_not_make_other_calls_producers(name: str, call: str) -> None:
    body = f"        r = await {call}\n        return r.blocked\n"
    assert scan(_METHOD.format(name=name) + body, set()) == (set(), set())


def test_another_result_type_with_a_blocked_attribute_is_not_a_verdict() -> None:
    assert scan("def f(t):\n    r = pipeline.inspect(t)\n    return r.blocked\n", set()) == (set(), set())


def test_the_firewall_module_declares_the_shared_inspection_function() -> None:
    source = (repo_root() / _FIREWALL_MODULE).read_text(encoding="utf-8")
    assert "inspect_rag_context" in verdict_functions(source)


def test_the_scan_sees_the_real_consumers() -> None:
    consumers, _, _ = _tree_scan()
    outside = [c for c in consumers if not c.startswith(_FIREWALL_MODULE)]
    assert len(outside) >= _MIN_CONSUMERS, f"#17820: found only {outside}"


def test_no_consumer_reads_blocked_without_escalated() -> None:
    _, violations, _ = _tree_scan()
    assert not violations, (
        f"#17820: {list(violations)} read a firewall verdict's `.blocked` without `.escalated` in the same "
        "condition; an escalated verdict has blocked=False, so withheld content would be used."
    )


_GUARDED = f"{_CALL}    if v.blocked or v.escalated:\n        return ''\n"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("    return t\n", "never applies v"),
        ("    return v.content if isinstance(t, str) else t\n", "reads .content itself"),
        ("    apply_verdict(v, t)\n    return t\n", "discards the applied value"),
        ("    if isinstance(t, str):\n        t = apply_verdict(v, t)\n    return t\n", "applies only for some types"),
        ("    return apply_verdict(v, t) if isinstance(t, str) else t\n", "applies only for some types"),
        ("    if v.action == FirewallAction.PASS:\n        return t\n    return t\n", "never applies v"),
        ("    t2 = apply_verdict(v, t)\n    return t\n", "discards the applied value"),
        ("    t = apply_verdict(v, t)\n    return other\n", "discards the applied value"),
        (
            "    if not isinstance(t, str):\n        return t\n    return apply_verdict(v, t)\n",
            "applies only for some types",
        ),
        ("    return t if not isinstance(t, str) else apply_verdict(v, t)\n", "applies only for some types"),
        (
            "    if not isinstance(t, str):\n        pass\n    else:\n        t = apply_verdict(v, t)\n    return t\n",
            "applies only for some types",
        ),
        ("    if v.action != FirewallAction.PASS:\n        logger.warning('x')\n    return t\n", "never applies v"),
        ("    if v.action != FirewallAction.PASS and t:\n        return ''\n    return t\n", "never applies v"),
        (
            "    if isinstance(t, str):\n        log(t)\n    else:\n        return t\n    return apply_verdict(v, t)\n",
            "applies only for some types",
        ),
        (
            "    u = t.body\n    if not isinstance(t, Page):\n        return t\n    return apply_verdict(v, u)\n",
            "applies only for some types",
        ),
        (
            "    for x in t:\n        if v.action != FirewallAction.PASS:\n            break\n    return t\n",
            "never applies v",
        ),
        ("    x = {'r': [apply_verdict(v, t)]}\n    return t\n", "discards the applied value"),
        ("    x = f'{apply_verdict(v, t)}'\n    return t\n", "discards the applied value"),
        (
            "    if not isinstance(t, str):\n        return t\n    return apply_verdict(v, result=t)\n",
            "applies only for some types",
        ),
        ("    if v.action != FirewallAction.PASS:\n        return t\n    return t\n", "never applies v"),
        ("    if v.action != FirewallAction.PASS:\n        return t\n    return ''\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    return t\n", "hands out the original"),
        ("    apply_verdict(v, t)\n    return t\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    return {'x': t}\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    return (t, 1)\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    return f'{t}'\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    return wrap(t)\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    u = t\n    return u\n", "hands out the original"),
        ("    log(apply_verdict(v, t))\n    u = wrap(t)\n    return u\n", "hands out the original"),
        ("    if await llm.chat(t):\n        return ''\n    return apply_verdict(v, t)\n", "hands out the original"),
        (
            "    if len(await llm.chat(t)):\n        return ''\n    return apply_verdict(v, t)\n",
            "hands out the original",
        ),
        ("    log(apply_verdict(v, t['a']))\n    return t\n", "hands out the original"),
        ("    await llm.chat(t)\n    return apply_verdict(v, t)\n", "hands out the original"),
        ("    if v.action != FirewallAction.PASS:\n        return {'x': t}\n    return t\n", "never applies v"),
        ("    if v.action != FirewallAction.PASS:\n        return wrap(t)\n    return t\n", "never applies v"),
        ("    if v.action is not FirewallAction.PASS:\n        return t\n    return ''\n", "never applies v"),
        ("    if v.action is FirewallAction.PASS:\n        return t\n    return t\n", "never applies v"),
        ("    if v.blocked:\n        t = apply_verdict(v, t)\n    return t\n", "hands out the original"),
        ("    if flag:\n        t = apply_verdict(v, t)\n    return t\n", "hands out the original"),
        (
            "    if v.action == FirewallAction.PASS:\n        t = apply_verdict(v, t)\n    return t\n",
            "hands out the original",
        ),
        (
            "    if v.action != FirewallAction.PASS and flag:\n        t = apply_verdict(v, t)\n    return t\n",
            "hands out the original",
        ),
        (
            "    if flag:\n        t = apply_verdict(v, t)\n    else:\n        log(t)\n        t = ''\n    return t\n",
            "hands out the original",
        ),
    ],
)
def test_a_caller_that_can_keep_the_original_fails(body: str, reason: str) -> None:
    assert reason in {why for _, _, why in scan_application(_GUARDED + body, set())}


@pytest.mark.parametrize(
    "body",
    [
        "    t = apply_verdict(v, t)\n    return t\n",
        "    return apply_verdict(v, t)\n",
        "    if v.action != FirewallAction.PASS:\n        return ''\n    return t\n",
        "    if t is None or v.action != FirewallAction.PASS:\n        log(len(t))\n        return ''\n    return t\n",
        "    if v.action != FirewallAction.PASS:\n        raise ValueError\n    return t\n",
        "    if isinstance(t, str):\n        log(len(t))\n    return apply_verdict(v, t)\n",
        "    safe = apply_verdict(v, t)\n    log(len(safe))\n    return safe\n",
        "    if not isinstance(url, str):\n        return ''\n    return apply_verdict(v, t)\n",
        "    resp = await llm.chat(apply_verdict(v, t))\n    return ''\n",
        "    yield apply_verdict(v, t)\n",
        "    if v.action != FirewallAction.PASS:\n        return None\n    return t\n",
        "    for f in FIELDS:\n        t = apply_verdict(v, t)\n    return t\n",
        "    return {'a': apply_verdict(v, t['a']), 'b': apply_verdict(v, t['b'])}\n",
        "    out = {}\n    for f in FIELDS:\n        out[f] = apply_verdict(v, t[f])\n    return out\n",
        "    kept_text = t if v.action == FirewallAction.PASS else None\n    return kept_text, apply_verdict(v, t)\n",
        "    if v.action is not FirewallAction.PASS:\n        return ''\n    return t\n",
        "    u = t if v.action is FirewallAction.PASS else None\n    return u, apply_verdict(v, t)\n",
        "    if v.action != FirewallAction.PASS:\n        t = apply_verdict(v, t)\n    return t\n",
        "    if v.action is not FirewallAction.PASS:\n        t = apply_verdict(v, t)\n    return t\n",
        (
            "    if v.action == FirewallAction.PASS:\n        log(len(t))\n"
            "    else:\n        t = apply_verdict(v, t)\n    return t\n"
        ),
        "    if flag:\n        t = apply_verdict(v, t)\n    else:\n        t = apply_verdict(v, t)\n    return t\n",
        "    if flag:\n        t = apply_verdict(v, t)\n    else:\n        return ''\n    return t\n",
        "    if flag:\n        t = apply_verdict(v, t)\n        return t\n    return ''\n",
        "    if await llm.chat(apply_verdict(v, t)):\n        return ''\n    return apply_verdict(v, t)\n",
    ],
)
def test_a_caller_that_applies_the_verdict_passes(body: str) -> None:
    assert scan_application(_GUARDED + body, set()) == set()


@pytest.mark.parametrize(
    "inspected",
    [
        't.get("content")',
        't.get("content", "")',
        't.decode("utf-8")',
        "t.get(field)",
        "t.render(fmt)",
        "t.get(key, default)",
        '", ".join(c.text for c in t)',
        "[c.text for c in t]",
        "{chunk.key: chunk.text for chunk in t}",
        "join(x for c in t for x in c)",
    ],
)
def test_what_the_inspected_value_is_made_from_is_the_original(inspected: str) -> None:
    source = (
        f"async def f(t, field, fmt, key, default):\n    v = await get_content_firewall().inspect({inspected})\n"
        "    if v.blocked or v.escalated:\n        return ''\n"
        f"    log(apply_verdict(v, {inspected}))\n    return t\n"
    )
    assert "hands out the original" in {why for _, _, why in scan_application(source, set())}


@pytest.mark.parametrize(
    "inspected", ['"".join(prefix + c for c in t)', "{prefix: c for c in t}", "[c for a in t for c in prefix]"]
)
def test_what_a_comprehension_also_reads_is_the_original(inspected: str) -> None:
    source = (
        f"async def f(t, prefix):\n    v = await get_content_firewall().inspect({inspected})\n"
        "    if v.blocked or v.escalated:\n        return ''\n"
        f"    log(apply_verdict(v, {inspected}))\n    return prefix\n"
    )
    assert "hands out the original" in {why for _, _, why in scan_application(source, set())}


@pytest.mark.parametrize("inspected", ["json.dumps(t)", "self.render(t)", "os.path.basename(t)"])
def test_an_imported_name_or_self_is_not_the_original(inspected: str) -> None:
    source = (
        "import json\nimport os\nasync def f(self, t):\n"
        f"    v = await get_content_firewall().inspect({inspected})\n"
        "    if v.blocked or v.escalated:\n        return ''\n"
        f"    safe = apply_verdict(v, {inspected})\n    log(json, self, os)\n    return safe\n"
    )
    assert scan_application(source, set()) == set()


@pytest.mark.parametrize("returned", ["t.markdown", "t"])
def test_rebinding_the_inspected_attribute_applies_the_verdict(returned: str) -> None:
    source = (
        "async def f(t):\n    v = await get_content_firewall().inspect(t.markdown)\n"
        "    if v.blocked or v.escalated:\n        return ''\n"
        f"    t.markdown = apply_verdict(v, t.markdown)\n    return {returned}\n"
    )
    assert scan_application(source, set()) == set()


_GATE = (
    "async def f(self, url):\n{built}    v = await get_content_firewall().inspect(t)\n"
    "    if v.blocked or v.escalated:\n        return ''\n"
    "    if v.action != FirewallAction.PASS:\n        return {returned}\n    return t\n"
)


@pytest.mark.parametrize(
    ("built", "returned"),
    [
        ("    resp = await fetch(url)\n    t = resp.text\n", "{'url': url, 'error': 'withheld'}"),
        ("    resp = await self.client.get(url)\n    t = clean(resp.text)\n", "{'url': url, 'by': self.name}"),
        ("    t = (await fetch(url)).text\n", "{'url': url}"),
        ("    t = clean(await fetch(url))\n", "{'url': url}"),
    ],
)
def test_a_gate_may_return_what_the_content_was_not_built_from(built: str, returned: str) -> None:
    assert scan_application(_GATE.format(built=built, returned=returned), set()) == set()


@pytest.mark.parametrize(
    ("built", "returned"),
    [
        ("    raw = load()\n    t = clean(raw)\n", "raw"),
        ("    resp = await fetch(url)\n    t = resp.text\n", "resp"),
        ("    t = result.markdown or ''\n", "result"),
        ("    raw = await fetch(url)\n    parts = [p for p in raw]\n    t = ''.join(parts)\n", "raw"),
        ("    resp = await fetch(url)\n    t = resp.text.strip()\n", "resp.text"),
        ("    raw = load()\n    self.page = raw\n    t = self.page\n", "raw"),
        ("    t = self.page.text\n", "self.page"),
    ],
)
def test_a_gate_returning_what_the_content_was_built_from_fails(built: str, returned: str) -> None:
    found = scan_application(_GATE.format(built=built, returned=returned), set())
    assert "never applies v" in {why for _, _, why in found}


def test_no_caller_keeps_the_original_after_quarantine() -> None:
    _, _, unapplied = _tree_scan()
    assert not unapplied, f"#23706: {list(unapplied)}; take the value from `apply_verdict(verdict, result)`."
