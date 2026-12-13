# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Static guard: an email / Teams Graph send needs an egress governor verdict ahead of it (#21867, #22470).

Used by ``email_egress_seams_test``; split out so the test file stays under the file-size ceiling.
Skipped by that test's repo sweep (it names the send endpoints it looks for).

Helper resolution: a bare-name call counts only for a same-module function, or a name
``from``-imported from a module that defines it, and not where a parameter or local binding
shadows it; ``self.x`` / ``cls.x`` only for a method of the same class. A helper counts only
if its governor call is unconditional (not under an ``if`` / ``try`` / loop) and no ``return``
precedes it; the same rule applies to the send function's own gate. The send function must
also bind the verdict to a name and test it in an ``if`` that returns or raises ahead of the
send. Known limit: a helper that only delegates to another helper is not followed.
"""

import ast
import re
from dataclasses import dataclass, field, replace

_GOVERNOR_CALLS = {"gate", "evaluate"}
_SMTP_MODULES = {"smtplib", "aiosmtplib"}
_GRAPH_MESSAGES = re.compile(r"/teams/[^/]*/channels/[^/]*/messages\b|(?<!/api)/chats/[^/]*/messages\b")
_GRAPH_MESSAGE_ACTION = re.compile(r"/messages/[^/]*/(send|reply|replyAll|forward)\b")
_CONDITIONAL_STMTS = (
    ast.If,
    ast.Try,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
)
_GMAIL_SENDERS = {"messages", "drafts"}


def _is_governor_call(sub: ast.AST) -> bool:
    """Whether *sub* is ``egress_governor.gate(...)`` / ``egress_governor.evaluate(...)``."""
    f = getattr(sub, "func", None)
    return (
        isinstance(sub, ast.Call)
        and isinstance(f, ast.Attribute)
        and f.attr in _GOVERNOR_CALLS
        and isinstance(f.value, ast.Name)
        and f.value.id == "egress_governor"
    )


def _is_helper_call(sub: ast.AST, names: set[str], methods: set[str]) -> bool:
    """Whether *sub* calls a governed bare-name function, or ``self.`` / ``cls.`` a governed method."""
    f = getattr(sub, "func", None)
    if not isinstance(sub, ast.Call):
        return False
    if isinstance(f, ast.Name):
        return f.id in names
    return (
        isinstance(f, ast.Attribute)
        and isinstance(f.value, ast.Name)
        and f.value.id in {"self", "cls"}
        and f.attr in methods
    )


def _eager_walk(node: ast.AST):
    """``ast.walk`` over code that always runs: skips short-circuit / ternary branches, lambdas and comprehensions."""
    yield node
    if isinstance(node, ast.BoolOp):
        children = node.values[:1]
    elif isinstance(node, ast.IfExp):
        children = [node.test]
    elif isinstance(node, ast.Lambda | ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp):
        children = []
    else:
        children = list(ast.iter_child_nodes(node))
    for child in children:
        yield from _eager_walk(child)


def _unconditional_nodes(body: list[ast.stmt]):
    """Nodes that run on every call of a body: not under if/try/loops/match, a nested def or a short-circuit."""
    for stmt in body:
        if isinstance(stmt, ast.With | ast.AsyncWith):
            yield from _unconditional_nodes(stmt.body)
        elif not isinstance(stmt, _CONDITIONAL_STMTS):
            yield from _eager_walk(stmt)


def _gate_lines(func: ast.FunctionDef | ast.AsyncFunctionDef, names: set[str], methods: set[str]) -> list[int]:
    """Lines of awaited governor / governed-helper calls that run on every call of *func* (same rule as helpers).

    The governor and its helpers are coroutines: an un-awaited call never runs its decision or audit.
    """
    awaited = (n.value for n in _unconditional_nodes(func.body) if isinstance(n, ast.Await))
    return [c.lineno for c in awaited if _is_governor_call(c) or _is_helper_call(c, names, methods)]


def _own_nodes(func: ast.FunctionDef | ast.AsyncFunctionDef):
    """Nodes of *func*'s own body, not those of a nested def, class or lambda."""
    stack = list(func.body)
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            stack.extend(ast.iter_child_nodes(n))


def _is_governed_def(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether every normal return of *func* follows an awaited governor call (so calling it yields a verdict)."""
    awaited = (n.value for n in _unconditional_nodes(func.body) if isinstance(n, ast.Await))
    gates = [c.lineno for c in awaited if _is_governor_call(c)]
    if not gates:
        return False
    return not any(isinstance(n, ast.Return) and n.lineno < min(gates) for n in _own_nodes(func))


def _local_bindings(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names *func* binds itself (parameters, assignments, loop / with / except targets, imports, nested defs)."""
    a = func.args
    bound = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x}
    for n in ast.walk(func):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store | ast.Del):
            bound.add(n.id)
        elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and n is not func:
            bound.add(n.name)
        elif isinstance(n, ast.Import | ast.ImportFrom):
            bound |= {(x.asname or x.name).split(".")[0] for x in n.names}
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
    return bound


def _verdict_names(stmt: ast.stmt, names: set[str], methods: set[str]) -> set[str]:
    """Names bound by *stmt* to the result of an awaited governor / governed-helper call."""
    value = getattr(stmt, "value", None)
    if not isinstance(stmt, ast.Assign | ast.AnnAssign) or value is None:
        return set()
    awaited = (n.value for n in _eager_walk(value) if isinstance(n, ast.Await))
    if not any(_is_governor_call(c) or _is_helper_call(c, names, methods) for c in awaited):
        return set()
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return {t.id for t in targets if isinstance(t, ast.Name)}


def _top_stmts(body: list[ast.stmt]):
    """Statements that run on every call (descending into ``with``), in source order."""
    for stmt in body:
        if isinstance(stmt, ast.With | ast.AsyncWith):
            yield from _top_stmts(stmt.body)
        else:
            yield stmt


def _verdict_honoured(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    names: set[str],
    methods: set[str],
    send_line: int,
) -> bool:
    """Whether *func* binds a verdict and, ahead of the send, returns or raises when it is tested.

    ``denied = await gate(...)`` then ``if denied ...: return`` (or ``raise``) at the top level of the body.
    A verdict that is awaited and discarded, or never tested, cannot stop the send.
    """
    bound: set[str] = set()
    for stmt in _top_stmts(func.body):
        if stmt.lineno >= send_line:
            break
        bound |= _verdict_names(stmt, names, methods)
        if isinstance(stmt, ast.If) and bound & {n.id for n in ast.walk(stmt.test) if isinstance(n, ast.Name)}:
            if any(isinstance(s, ast.Return | ast.Raise) for s in stmt.body):
                return True
    return False


def _smtp_names(tree: ast.Module) -> set[str]:
    """Local names for an SMTP module or its client class (``import smtplib as s``, ``from smtplib import SMTP``)."""
    names = set(_SMTP_MODULES)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names |= {a.asname for a in n.names if a.asname and a.name.split(".")[0] in _SMTP_MODULES}
        elif isinstance(n, ast.ImportFrom) and not n.level and (n.module or "").split(".")[0] in _SMTP_MODULES:
            names |= {a.asname or a.name for a in n.names}
    return names


def _smtp_call(value: ast.AST | None, names: set[str] | frozenset[str] = frozenset(_SMTP_MODULES)) -> bool:
    """Whether *value* constructs an ``smtplib`` / ``aiosmtplib`` client (through any alias in *names*)."""
    if isinstance(value, ast.Starred):
        value = value.value
    return isinstance(value, ast.Call) and any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(value.func))


def _bind_key(target: ast.AST, cls: str | None = None) -> str | None:
    """The bound name: ``x`` for a Name, ``Class.x`` for ``self.x`` / ``cls.x`` in a class, ``obj.x`` otherwise."""
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
        owner = cls if cls and target.value.id in {"self", "cls"} else target.value.id
        return f"{owner}.{target.attr}"
    return None


def _walk_in_class(node: ast.AST, cls: str | None = None):
    """``ast.walk`` yielding ``(node, enclosing class name)`` so instance attributes stay under their class."""
    yield node, cls
    inner = node.name if isinstance(node, ast.ClassDef) else cls
    for child in ast.iter_child_nodes(node):
        yield from _walk_in_class(child, inner)


def _pair_elts(ts: list[ast.expr], vs: list[ast.expr]) -> tuple[list, list, list]:
    """Pair unpacking targets with values from the start up to a star and from the end after it.

    Returns the determinable (target, value) pairs and the targets / values left unpaired.
    """
    star = lambda x: isinstance(x, ast.Starred)  # noqa: E731
    n, has_star = min(len(ts), len(vs)), any(star(x) for x in (*ts, *vs))
    head = 0
    while head < n and not (star(ts[head]) or star(vs[head])):
        head += 1
    tail = 0
    while has_star and tail < n - head and not (star(ts[-1 - tail]) or star(vs[-1 - tail])):
        tail += 1
    pairs = list(zip(ts[:head], vs[:head])) + list(zip(ts[len(ts) - tail :], vs[len(vs) - tail :]))
    return pairs, ts[head : len(ts) - tail], vs[head : len(vs) - tail]


def _holds_smtp(value: ast.AST, names: set[str]) -> bool:
    """Whether *value* is, or nests inside tuples / lists / stars, an SMTP client constructor."""
    if isinstance(value, ast.Starred):
        value = value.value
    if isinstance(value, ast.Tuple | ast.List):
        return any(_holds_smtp(e, names) for e in value.elts)
    return _smtp_call(value, names)


def _leaf_targets(t: ast.AST):
    """Name / attribute targets of *t*, descending into nested tuples and skipping starred ones."""
    if isinstance(t, ast.Tuple | ast.List):
        for e in t.elts:
            yield from _leaf_targets(e)
    elif not isinstance(t, ast.Starred):
        yield t


def _unpacked_clients(t: ast.Tuple | ast.List, value: ast.AST, names: set[str]) -> list[ast.AST]:
    """Targets of tuple *t* bound to an SMTP client by *value*; nested tuples recurse, unpairable ones bind all."""
    if not isinstance(value, ast.Tuple | ast.List):
        return []
    pairs, rest_t, rest_v = _pair_elts(t.elts, value.elts)
    out: list[ast.AST] = []
    for tgt, val in pairs:
        if isinstance(tgt, ast.Tuple | ast.List):
            out += _unpacked_clients(tgt, val, names)
        elif _smtp_call(val, names):
            out.append(tgt)
    if any(_holds_smtp(v, names) for v in rest_v):
        out += [x for r in rest_t for x in _leaf_targets(r)]
    return out


def _bound_clients(n: ast.AST, names: set[str] | frozenset[str] = frozenset(_SMTP_MODULES)) -> list[ast.AST]:
    """Targets of *n* bound to an SMTP client: Assign / AnnAssign / walrus / ``with as`` / tuple unpacking."""
    if isinstance(n, ast.Assign):
        if _smtp_call(n.value, names):
            return list(n.targets)
        return [
            x for t in n.targets if isinstance(t, ast.Tuple | ast.List) for x in _unpacked_clients(t, n.value, names)
        ]
    if isinstance(n, ast.AnnAssign | ast.NamedExpr):
        return [n.target] if _smtp_call(n.value, names) else []
    if isinstance(n, ast.withitem) and _smtp_call(n.context_expr, names) and n.optional_vars is not None:
        return [n.optional_vars]
    return []


def _smtp_clients(tree: ast.Module) -> set[str]:
    """Keys (``x`` or ``Class.x``) bound anywhere in the module to an ``smtplib`` / ``aiosmtplib`` client."""
    names = _smtp_names(tree)
    return {k for n, c in _walk_in_class(tree) for t in _bound_clients(n, names) if (k := _bind_key(t, c))}


def _gmail_resources(tree: ast.Module) -> set[str]:
    """Keys bound to a Gmail ``messages()`` / ``drafts()`` resource, so ``res.send(...)`` is still a Gmail send."""
    found = set()
    for n, c in _walk_in_class(tree):
        value = getattr(n, "value", None)
        if isinstance(n, ast.Assign | ast.AnnAssign | ast.NamedExpr) and _is_gmail_resource(value):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            found |= {k for t in targets if (k := _bind_key(t, c))}
    return found


def _is_gmail_resource(value: ast.AST | None) -> bool:
    """Whether *value* is a ``….messages()`` / ``….drafts()`` call."""
    return isinstance(value, ast.Call) and getattr(value.func, "attr", "") in _GMAIL_SENDERS


def _uses_smtp(node: ast.AST, names: set[str] | frozenset[str] = frozenset(_SMTP_MODULES)) -> bool:
    """Whether *node* references an SMTP client module or alias (``send_message`` alone is too common a name)."""
    return any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(node))


def _fstring_text(node: ast.JoinedStr, consts: dict[str, str]) -> str:
    """The f-string with each interpolation as ``x`` (or its module constant), so a URL template is matchable."""
    parts = []
    for v in node.values:
        if isinstance(v, ast.Constant):
            parts.append(str(v.value))
        else:
            inner = getattr(v, "value", None)
            parts.append(consts.get(inner.id, "x") if isinstance(inner, ast.Name) else "x")
    return "".join(parts)


def _module_str_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` assignments, so a send URL held in a constant is still recognised."""
    return {
        t.id: stmt.value.value
        for stmt in tree.body
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
        for t in stmt.targets
        if isinstance(t, ast.Name)
    }


def _is_send_url(text: str, posts: bool) -> bool:
    """Whether a URL is Graph ``sendMail``, a message ``send``/``reply``/``forward``, or a Teams messages post."""
    return "/sendMail" in text or bool(_GRAPH_MESSAGE_ACTION.search(text)) or (posts and _is_graph_message_post(text))


def _is_post_call(call: ast.Call) -> bool:
    """Whether *call* issues a POST: a ``.post(...)`` call, or a ``"POST"`` method literal among its arguments."""
    if isinstance(call.func, ast.Attribute) and call.func.attr == "post":
        return True
    args = [*call.args, *(k.value for k in call.keywords)]
    return any(isinstance(a, ast.Constant) and str(a.value).upper() == "POST" for a in args)


def _posted_nodes(func: ast.AST) -> set[int]:
    """ids of nodes that feed a POST: in a posting call's arguments, or assigned to a name passed to one."""
    calls = [c for c in ast.walk(func) if isinstance(c, ast.Call) and _is_post_call(c)]
    args = [a for c in calls for a in (*c.args, *(k.value for k in c.keywords))]
    posted = {id(x) for a in args for x in ast.walk(a)}
    names = {x.id for a in args for x in ast.walk(a) if isinstance(x, ast.Name)}
    for n in ast.walk(func):
        if isinstance(n, ast.Assign | ast.AnnAssign) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            if any(isinstance(t, ast.Name) and t.id in names for t in targets):
                posted |= {id(x) for x in ast.walk(n.value)}
    return posted


def _is_graph_message_post(text: str) -> bool:
    """Whether a URL string is a Graph chat (``/chats/{id}/messages``) or channel messages endpoint."""
    return bool(_GRAPH_MESSAGES.search(text))


def _is_client_send(call: ast.Call, smtp_module: bool, scope: "_Scope") -> bool:
    """Whether *call* is a Gmail ``messages()/drafts().send``, or an SMTP ``sendmail`` / ``send_message``."""
    if not isinstance(call.func, ast.Attribute):
        return False
    inner = call.func.value
    receiver = _bind_key(inner, scope.cls)
    gmail = call.func.attr == "send" and (_is_gmail_resource(inner) or receiver in scope.resources)
    smtp = smtp_module or receiver in scope.clients
    return gmail or call.func.attr == "sendmail" or (smtp and call.func.attr == "send_message")


def _is_send_node(sub: ast.AST, posted: set[int], consts: dict[str, str]) -> bool:
    """Whether one AST node is a send URL (literal, f-string or module constant); Teams URLs only when posted."""
    posts = id(sub) in posted
    if isinstance(sub, ast.Constant):
        return isinstance(sub.value, str) and _is_send_url(sub.value, posts)
    if isinstance(sub, ast.JoinedStr):
        return _is_send_url(_fstring_text(sub, consts), posts)
    return isinstance(sub, ast.Name) and sub.id in consts and _is_send_url(consts[sub.id], posts)


@dataclass(frozen=True)
class _Scope:
    """Module-level facts the send detector needs: URL constants, SMTP client keys, Gmail resource keys."""

    consts: dict[str, str] = field(default_factory=dict)
    clients: frozenset[str] = frozenset()
    resources: frozenset[str] = frozenset()
    smtp_names: frozenset[str] = frozenset(_SMTP_MODULES)
    cls: str | None = None


def _send_lines(node: ast.AST, scope: _Scope | None = None) -> list[int]:
    """Line numbers where *node* reaches an email-send endpoint."""
    scope = scope or _Scope()
    smtp_module, posted = _uses_smtp(node, scope.smtp_names), _posted_nodes(node)
    return [
        sub.lineno
        for sub in ast.walk(node)
        if _is_send_node(sub, posted, scope.consts)
        or (isinstance(sub, ast.Call) and _is_client_send(sub, smtp_module, scope))
    ]


def governed_helper_names(source: str) -> set[str]:
    """Module-level functions in *source* with an unconditional governor call (what other modules may import)."""
    funcs = (n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef))
    return {f.name for f in funcs if _is_governed_def(f)}


def _imported_governed(tree: ast.Module, package: str, governed: dict[str, set[str]]) -> set[str]:
    """Local names bound by ``from <module> import name`` where <module> defines *name* as a governed helper."""
    found = set()
    for node in (n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)):
        parts = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
        module = ".".join(p for p in [*parts, node.module or ""] if p)
        found |= {a.asname or a.name for a in node.names if a.name in governed.get(module, ())}
    return found


def _class_methods(tree: ast.Module) -> dict[ast.AST, ast.ClassDef | None]:
    """Each function node in *tree* mapped to its directly enclosing class (None when not a method)."""
    owner = {n: None for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        owner.update({m: cls for m in cls.body if m in owner})
    return owner


def ungoverned_email_sends(source: str, governed: dict[str, set[str]] | None = None, package: str = "") -> list[str]:
    """Functions in *source* that send email with no governor verdict ahead of the send.

    ``governed`` maps a dotted module to its governed helper names; ``package`` is the dotted package
    of *source* (to resolve relative imports). An imported helper counts only if its defining module is in ``governed``.
    """
    tree = ast.parse(source)
    owner = _class_methods(tree)
    scope = _Scope(
        _module_str_constants(tree),
        frozenset(_smtp_clients(tree)),
        frozenset(_gmail_resources(tree)),
        frozenset(_smtp_names(tree)),
    )
    local = {f.name for f, c in owner.items() if c is None and _is_governed_def(f)}
    names = local | _imported_governed(tree, package, governed or {})
    offenders = []
    for func, cls in owner.items():
        methods = {m.name for m in cls.body if m in owner and _is_governed_def(m)} if cls else set()
        fnames = names - _local_bindings(func)  # a parameter or local binding shadows the helper
        sends = _send_lines(func, replace(scope, cls=cls.name if cls else None))
        gates = _gate_lines(func, fnames, methods)
        if sends and not (gates and min(gates) < min(sends) and _verdict_honoured(func, fnames, methods, min(sends))):
            offenders.append(f"{func.name}:{min(sends)}")
    return offenders
