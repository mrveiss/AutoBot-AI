# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Reads from ``main.py``'s syntax which routes it puts on the application, and with which gate.

The parser behind ``test_prometheus_scrape_is_unauthenticated_14339.py`` (the
registry of surfaces left open) and ``main_route_surface_14415_test.py``.
Four idioms are read: ``include_router``, a route decorator, ``add_*route`` and
``mount``/``host``. Two more ways in are closed around them: a call that hands
the application to an imported function is followed into that function
(``_handed_over``), and any other use of a route-adding attribute of the
application, such as ``add = app.include_router`` or ``app.routes.append``, is
reported (``_unread_app_uses``).

What a receiver is (#14415): the application, or a router this module built
itself with ``APIRouter(...)``. **Every other receiver is reported**, a bare
name included. The default used to be the other way round: an unknown name was
taken for a different object and skipped, so a function parameter or a
conditional assignment that held the application hid the route. No data-flow
analysis is attempted; the reader is told to write it plainly instead.
"""

from __future__ import annotations

import ast
import re
from collections import Counter

from autobot_shared.paths import project_root

_HTTP_VERB_DECORATORS = {
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "options",
    "head",
    "trace",
    "websocket",
    "api_route",
    "route",
    "websocket_route",
}
#: ``app.<name>(path, endpoint)``: FastAPI's two and Starlette's two.
_ADD_ROUTE_METHODS = {"add_api_route", "add_api_websocket_route", "add_route", "add_websocket_route"}
#: ``app.<name>(path_or_host, sub_app)``: grafts a whole application.
_SUB_APP_METHODS = {"mount", "host"}
_BACKEND_ROOT = project_root() / "autobot-slm-backend"
#: Imported functions that take the application and put no route on it: they set handlers and middleware.
_ADDS_NO_ROUTE = {"register_validation_error_handlers", "install_middleware"}
#: Attributes ``main.py`` reads that share a route-adding method's name; ``settings`` is the configuration.
_NOT_A_ROUTE = {"settings.host"}


def _main_source() -> str:
    return (_BACKEND_ROOT / "main.py").read_text(encoding="utf-8")


def _main_tree() -> ast.Module:
    return ast.parse(_main_source())


def _app_aliases(tree: ast.Module) -> frozenset[str]:
    """Module-level names bound directly (transitively) to `app` (#14366).

    One pass over `tree.body` in source order: `x = app` followed later by
    `y = x` extends the known set, because `known` already contains `x` by
    the time the second assignment is read. Deliberately scoped to the
    module's *top-level* statements — an alias introduced inside a function
    body (a helper that takes the app as a parameter, a closure) is a
    different, open-ended problem that #14366 records as future work rather
    than one this pass closes.
    """
    known = {"app"}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not (isinstance(node.value, ast.Name) and node.value.id in known):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                known.add(target.id)
    known.discard("app")
    return frozenset(known)


def _own_routers(tree: ast.Module) -> frozenset[str]:
    """Names that hold a router built here and nothing else, in any scope (#14415).

    A name counts only when every binding of it is ``name = APIRouter(...)``.
    One other binding, such as a parameter, an import or a second assignment,
    and the name may hold the application, so it is not listed.
    """
    imported = 0  # bindings of the constructor's own name that are FastAPI's; any other may return anything
    bindings: Counter[str] = Counter()
    routers: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bindings[node.id] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, ast.ImportFrom) and node.module == "fastapi":
            imported += sum(alias.name == "APIRouter" and alias.asname is None for alias in node.names)
        elif isinstance(node, ast.alias):
            bindings[(node.asname or node.name).split(".")[0]] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar, ast.ExceptHandler)) and node.name:
            bindings[node.name] += 1
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if ast.unparse(node.value.func).split(".")[-1] == "APIRouter":
                routers.update(target.id for target in node.targets if isinstance(target, ast.Name))
    if bindings["APIRouter"] != imported:
        return frozenset()
    return frozenset(name for name, count in routers.items() if bindings[name] == count)


def _is_app_receiver(receiver: ast.expr, aliases: frozenset[str] = frozenset()) -> bool:
    """Whether a call's receiver is the application object itself, or a known
    module-level alias of it (#14366).

    A named helper, not an inline condition, so the tests below can pin the
    decision rather than restate it. Restating it is how two tests here came
    to pass while the production branch they claimed to guard was deleted.
    """
    return isinstance(receiver, ast.Name) and (receiver.id == "app" or receiver.id in aliases)


def _receiver_kind(receiver: ast.expr, aliases: frozenset[str], routers: frozenset[str] = frozenset()) -> str:
    """Classify a call's receiver as `"app"`, `"skip"`, or `"unparseable"`.

    Shared by every matcher below so the fail-closed rule is defined once:
    `app` or a known alias resolves; a router this module built itself
    (`_own_routers`) is a legitimately different object — a router mounting
    its own sub-router — and is skipped; anything else (another bare name, an
    attribute chain like `app.router`, a call result, a subscript) cannot be
    proven to miss the app, so it is reported rather than silently skipped.
    `app.router.include_router(...)` proved that an attribute chain can reach
    the app just as directly as a bare name, and a parameter that holds the
    app that a bare name can (#14415).
    """
    if _is_app_receiver(receiver, aliases):
        return "app"
    if isinstance(receiver, ast.Name) and receiver.id in routers:
        return "skip"
    return "unparseable"


def _is_plain_name_arg(call: ast.Call) -> bool:
    """Whether the first argument is a bare router name this parser can read."""
    return bool(call.args) and isinstance(call.args[0], ast.Name)


def _is_empty_constructor(value: ast.expr) -> bool:
    """`list()`, `tuple()`, `set()` with no arguments.

    These parse as calls, so the collection-literal rule does not see them, and
    the residual below would read them as gates. They are statically resolvable
    — a no-argument builtin constructor is empty by definition — so they belong
    with the literals rather than with the names this check cannot evaluate.
    """
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id in {"list", "tuple", "set", "dict"}
        and not value.args
        and not value.keywords
    )


def _is_gated(call: ast.AST) -> bool:
    """Whether a registration actually carries a gate, not merely the keyword.

    Stated by kind, not as a list of empty forms, so an unlisted form does not read as gated:

    * **Any constant is ungated.** `None`, `False`, `0`, `""` — no constant is
      a sequence of dependencies, so none of them can gate anything.
    * **An empty collection is ungated** — the `[]`, `()` and `{}` literals,
      and a no-argument `list()` / `tuple()` / `set()` / `dict()`, which parse
      as calls rather than literals but construct exactly the same nothing.
      `{}` belongs here for the same reason as the rest: FastAPI stores
      `list(dependencies or [])`, and an empty dict is falsy.
    * **Everything else is gated** — a name, an attribute, a call, a
      non-empty collection.

    That last line is the residual, stated rather than hidden: this check
    cannot evaluate what a name points at, so `dependencies=some_empty_var`
    reads as gated. Resolving it needs the value, not the syntax. It is the
    permissive direction, which is why the two rules above are exhaustive by
    kind instead of by enumeration — a form nobody listed now falls into the
    constant or collection rules rather than through a gap beneath them.
    """
    for keyword in getattr(call, "keywords", []):
        if keyword.arg != "dependencies":
            continue
        value = keyword.value
        if isinstance(value, ast.Constant):
            return False
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)) and not value.elts:
            return False
        if isinstance(value, ast.Dict) and not value.keys:
            return False
        if _is_empty_constructor(value):
            return False
        return True
    return False


def _record(calls: dict, unparseable: list, idiom: str, name: str, node, lineno: int) -> None:
    """Store a public-surface registration, reporting an ambiguous name.

    Registrations are keyed by name because the registry declares names. A name
    is not a unique identity for a route surface, though: a router and an
    endpoint function can carry the same one. The three collectors overwrote
    each other, so the last registration won — and FastAPI resolves
    first-match-wins, meaning the overwritten one is what serves. The check
    reported clean about a route it was not looking at.

    Two registrations of one name are reported when they cannot be the same
    declaration:

    * **Different idioms.** An `@app.get` endpoint named after a declared router
      borrows that router's registry entry while being a different surface. Both
      may be ungated, so comparing gating alone does not catch it.
    * **Same idiom, different gating.** One carries the service-management
      dependency and the other does not.

    The same router mounted twice with identical gating — two prefixes, both
    gated — is a legitimate FastAPI pattern and is deliberately left alone.
    """
    previous = calls.get(name)
    if previous is None:
        calls[name] = (idiom, node)
        return
    prior_idiom, prior_node = previous
    if prior_idiom != idiom:
        unparseable.append(
            f"line {lineno}: {name} registered as both {prior_idiom} and {idiom}; "
            "the registry declares names, so it cannot say which surface it covers"
        )
    elif _is_gated(prior_node) != _is_gated(node):
        unparseable.append(
            f"line {lineno}: {name} registered twice with different gating; "
            "first-match-wins means the ungated registration serves"
        )


def _app_mounts(
    tree: ast.Module | None = None, aliases: frozenset[str] | None = None
) -> tuple[dict[str, ast.Call], list[str]]:
    """`app.include_router(...)` calls, split into readable and unreadable.

    Read structurally rather than executed: importing `main` works from a shell
    but not under pytest, where `api` resolves as a different namespace package
    and the import dies on an unrelated router. Parsing gets at the same wiring
    without depending on which of the two import environments is in play.

    This asserts on the shape of the call — which keywords it carries — not on
    the text of the line, so reformatting cannot make it pass or fail.

    Scope limit, stated because review demonstrated it: `ast.walk` finds the call
    wherever it sits, so wrapping the mount in a branch that never runs leaves
    these tests green. What is verified is that the wiring is *declared*
    correctly, not that it *executes*. The direction of that blind spot is
    "looks mounted but is not" — a 404, not an exposure — so it cannot hide a
    leak. Closing it means making `main` importable under pytest, which is a
    separate problem from this one.
    """
    tree = tree if tree is not None else _main_tree()
    aliases = _app_aliases(tree) if aliases is None else aliases
    routers = _own_routers(tree)
    calls: dict[str, ast.Call] = {}
    unparseable: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "include_router":
            continue
        receiver = node.func.value
        kind = _receiver_kind(receiver, aliases, routers)
        if kind == "skip":
            # A router built in this module: a router-on-router include — a
            # different question, correctly skipped.
            continue
        if kind == "unparseable":
            unparseable.append(f"line {node.lineno}: receiver {ast.dump(receiver)[:70]}")
            continue
        if _is_plain_name_arg(node):
            _record(calls, unparseable, "include_router", node.args[0].id, node, node.lineno)
        else:
            shape = ast.dump(node.args[0])[:80] if node.args else "no arguments"
            unparseable.append(f"line {node.lineno}: argument {shape}")
    return {name: node for name, (_, node) in calls.items()}, unparseable


def _decorator_calls(tree: ast.Module, aliases: frozenset[str]) -> tuple[dict[str, ast.Call], list[str]]:
    """Every `@app.<verb>(...)` route decorator in `main.py` (#14363).

    Keyed by the decorated function's name — the identifier the registry
    block can name, the same way it names a router variable. Only recognised
    HTTP-verb attributes (`get`, `post`, ... `websocket`) are treated as
    route registration; other decorators on `app` (`exception_handler`,
    `on_event`, ...) are not routes and are correctly ignored. Among the
    recognised verbs, a receiver this parser cannot resolve to either `app`
    or a clearly different object is reported rather than skipped, matching
    `_app_mounts`'s fail-closed rule.
    """
    routers = _own_routers(tree)
    calls: dict[str, ast.Call] = {}
    unparseable: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for deco in node.decorator_list:
            if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)):
                continue
            if deco.func.attr not in _HTTP_VERB_DECORATORS:
                continue
            receiver = deco.func.value
            kind = _receiver_kind(receiver, aliases, routers)
            if kind == "skip":
                continue
            if kind == "unparseable":
                unparseable.append(f"line {deco.lineno}: receiver {ast.dump(receiver)[:70]}")
                continue
            _record(calls, unparseable, "decorator", node.name, deco, node.lineno)
    return {name: node for name, (_, node) in calls.items()}, unparseable


def _endpoint_arg(call: ast.Call) -> ast.expr | None:
    """The `endpoint` argument of an `add_*route(...)` call, positional or keyword (Starlette calls it `route`)."""
    if len(call.args) >= 2:
        return call.args[1]
    for kw in call.keywords:
        if kw.arg in ("endpoint", "route"):
            return kw.value
    return None


def _add_api_route_calls(tree: ast.Module, aliases: frozenset[str]) -> tuple[dict[str, ast.Call], list[str]]:
    """Every `app.add_api_route(...)` call in `main.py` (#14363), and its websocket and Starlette kin (#14415).

    Keyed by the endpoint callable's name when it is a bare function name;
    anything else — a lambda, an attribute, a call result — is unparseable
    rather than silently skipped, the same "cannot read this must not look
    like nothing here" rule `_app_mounts` already applies to router mounts.
    """
    routers = _own_routers(tree)
    calls: dict[str, ast.Call] = {}
    unparseable: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _ADD_ROUTE_METHODS:
            continue
        receiver = node.func.value
        kind = _receiver_kind(receiver, aliases, routers)
        if kind == "skip":
            continue
        if kind == "unparseable":
            unparseable.append(f"line {node.lineno}: receiver {ast.dump(receiver)[:70]}")
            continue
        endpoint = _endpoint_arg(node)
        if isinstance(endpoint, ast.Name):
            _record(calls, unparseable, "add_api_route", endpoint.id, node, node.lineno)
        else:
            shape = ast.dump(endpoint)[:80] if endpoint is not None else "no endpoint argument"
            unparseable.append(f"line {node.lineno}: endpoint {shape}")
    return {name: node for name, (_, node) in calls.items()}, unparseable


def _sub_app_mounts(tree: ast.Module, aliases: frozenset[str]) -> tuple[dict[str, ast.Call], list[str]]:
    """Every `app.mount(path, sub_app)` and `app.host(host, sub_app)` in `main.py` (#14415).

    Keyed by the sub-application's bare name; any other form is unparseable. No
    dependency of the parent reaches the routes inside, and neither method takes
    a `dependencies` argument, so a sub-application is never gated here: it
    needs its own line in the registry. A call that passes the argument anyway
    is reported, so that it cannot read as a gate.
    """
    routers = _own_routers(tree)
    calls: dict[str, ast.Call] = {}
    unparseable: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _SUB_APP_METHODS:
            continue
        kind = _receiver_kind(node.func.value, aliases, routers)
        if kind == "skip":
            continue
        sub_app = (
            node.args[1] if len(node.args) >= 2 else next((k.value for k in node.keywords if k.arg == "app"), None)
        )
        if kind == "unparseable" or not isinstance(sub_app, ast.Name) or "dependencies" in _keywords(node):
            unparseable.append(f"line {node.lineno}: {ast.unparse(node)[:80]}")
            continue
        _record(calls, unparseable, "mount", sub_app.id, node, node.lineno)
    return {name: node for name, (_, node) in calls.items()}, unparseable


def _may_add_a_route(node: ast.Attribute, aliases: frozenset[str], routers: frozenset[str], read: set[int]) -> bool:
    """Whether *node*, which no collector reads, can put a route on the application.

    Any receiver but a router built here may be the application, as in `_receiver_kind`. A verb such as ``get``
    counts on a bare name only: on a longer chain it is nearly always a mapping's.
    """
    kind = _receiver_kind(node.value, aliases, routers)
    if kind == "app" and node.attr in {"router", "routes"}:
        return True
    adding = _ADD_ROUTE_METHODS | _SUB_APP_METHODS | {"include_router"}
    if isinstance(node.value, ast.Name):
        adding |= _HTTP_VERB_DECORATORS
    return kind != "skip" and node.attr in adding and id(node) not in read and ast.unparse(node) not in _NOT_A_ROUTE


def _unread_app_uses(tree: ast.Module, aliases: frozenset[str]) -> list[str]:
    """Route-adding attributes used in a way no collector reads, on the application or on what may be it.

    The collectors read a call ``app.mount(...)`` and a decorator ``@app.get(...)``. The same attribute kept in
    a name, passed on, or called outside a decorator (``app.get("/x")(handler)``) adds a route they never see,
    and so does the route list itself (``app.routes``, ``app.router``).
    """
    read: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            read |= {id(deco.func) for deco in node.decorator_list if isinstance(deco, ast.Call)}
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") not in _HTTP_VERB_DECORATORS:
            read.add(id(node.func))
    routers = _own_routers(tree)
    return [
        f"line {node.lineno}: {ast.unparse(node)} used outside a plain call or decorator"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and _may_add_a_route(node, aliases, routers, read)
    ]


def _imported_function(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    """The function *name* that *tree* imports from a module of this backend, or None if it cannot be read."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        original = next((a.name for a in node.names if (a.asname or a.name) == name), None)
        source = _BACKEND_ROOT / f"{node.module.replace('.', '/')}.py"
        if original and source.is_file():
            body = ast.parse(source.read_text(encoding="utf-8")).body
            return next((f for f in body if isinstance(f, ast.FunctionDef) and f.name == original), None)
    return None


def _is_empty_gate(value: ast.expr) -> bool:
    """An argument that gates nothing where a helper expects its dependencies."""
    return not _is_gated(ast.Call(func=ast.Name("f"), args=[], keywords=[ast.keyword("dependencies", value)]))


def _takes_exactly(helper: ast.FunctionDef, call: ast.Call) -> bool:
    """Whether *call* fills every parameter of *helper* by position, and *helper* has only plain ones.

    A default or a ``*gate`` left out by the caller gates nothing, and the body does not show it.
    """
    spec = helper.args
    plain = not (spec.defaults or spec.vararg or spec.kwonlyargs or spec.kwarg or spec.posonlyargs)
    positional = not call.keywords and not any(isinstance(arg, ast.Starred) for arg in call.args)
    return plain and positional and 0 < len(call.args) == len(spec.args)


def _read_helper(tree: ast.Module, call: ast.Call, aliases: frozenset[str]) -> tuple[dict[str, ast.AST], list[str]]:
    """The routes the imported function called by *call* puts on the application it is handed.

    Read only in the one shape ``mount_backend_read_routers`` has: plain parameters, each filled by position,
    the application first and no empty gate among the others. The function's own hand-overs are not followed any
    further; all of this is reported instead.
    """
    site = f"line {call.lineno}: {ast.unparse(call)[:80]}"
    helper = _imported_function(tree, call.func.id) if isinstance(call.func, ast.Name) else None
    readable = helper is not None and _takes_exactly(helper, call) and _is_app_receiver(call.args[0], aliases)
    if not readable or any(_is_empty_gate(value) or _is_app_receiver(value, aliases) for value in call.args[1:]):
        return {}, [f"{site} hands the application to something this check cannot read"]
    body = ast.Module(body=helper.body, type_ignores=[])
    # The helper's own parameter is the application there, and main.py's names mean nothing in it.
    calls, unreadable = _all_bypass_calls(body, frozenset({helper.args.args[0].arg}))
    return calls, [f"{site}: {problem}" for problem in unreadable]


def _idiom(call: ast.Call) -> str:
    """The idiom that a collected registration used, read from the call itself so that no merge can relabel it."""
    if call.func.attr in _HTTP_VERB_DECORATORS:
        return "decorator"
    if call.func.attr in _ADD_ROUTE_METHODS:
        return "add_api_route"
    return "mount" if call.func.attr in _SUB_APP_METHODS else "include_router"


def _handed_over(tree: ast.Module, aliases: frozenset[str]) -> tuple[dict[str, ast.AST], list[str]]:
    """Routes added by functions the application is handed to; ``main.py`` mounts three routers this way (#23533).

    Every call that takes the application is followed or reported, except the two in ``_ADDS_NO_ROUTE``. One to
    a function defined in *tree* itself is reported: a parameter is not known to be the application in there.
    """
    calls: dict[str, tuple[str, ast.AST]] = {}
    unreadable: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not any(_is_app_receiver(value, aliases) for value in [*node.args, *(kw.value for kw in node.keywords)]):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in _ADDS_NO_ROUTE:
            continue
        found, problems = _read_helper(tree, node, aliases)
        unreadable += problems
        for name, call in found.items():
            _record(calls, unreadable, _idiom(call), name, call, node.lineno)
    return {name: node for name, (_, node) in calls.items()}, unreadable


def _all_bypass_calls(
    tree: ast.Module | None = None, aliases: frozenset[str] | None = None
) -> tuple[dict[str, ast.AST], list[str]]:
    """Every route-adding call in `main.py` that can make a route reachable
    from outside, across all four idioms the registry must see (#14363,
    #14366, #14415): `app.include_router(...)`, `@app.<verb>(...)`,
    `app.add_api_route(...)` and `app.mount(...)`, each resolved through any
    module-level alias of `app`.

    Merged into one map rather than checked with four separate registry
    tests, because the registry answers a single question per name — is this
    declared? — regardless of which idiom put the name there. Extending the
    one gate, not adding a second one beside it.
    """
    tree = tree if tree is not None else _main_tree()
    aliases = _app_aliases(tree) if aliases is None else aliases
    router_calls, unparseable = _app_mounts(tree, aliases)
    decorator_calls, decorator_unparseable = _decorator_calls(tree, aliases)
    api_route_calls, api_route_unparseable = _add_api_route_calls(tree, aliases)

    mounted, mounted_unparseable = _sub_app_mounts(tree, aliases)
    handed_over, handed_over_unparseable = _handed_over(tree, aliases)

    # NOT `dict.update` across them. That is the same name-keyed collapse
    # the collectors themselves had, one layer up: a name registered by two
    # different idioms silently kept the last, and when the colliding name was
    # already on the registry's open list the resulting ungated route passed
    # with zero failures. Reconciled through `_record` so every registration is
    # judged by the same rule wherever it came from.
    calls: dict[str, tuple[str, ast.AST]] = {}
    merged: list[str] = [*unparseable, *decorator_unparseable, *api_route_unparseable, *mounted_unparseable]
    merged += [*handed_over_unparseable, *_unread_app_uses(tree, aliases)]
    for source in (router_calls, decorator_calls, api_route_calls, mounted, handed_over):
        for name, node in source.items():
            _record(calls, merged, _idiom(node), name, node, getattr(node, "lineno", 0))
    return {name: node for name, (_, node) in calls.items()}, merged


def _bypass_calls() -> dict[str, ast.AST]:
    """`_all_bypass_calls()` against the real `main.py`, asserting every call
    was readable.

    Mirrors `_mount_calls`'s contract for the merged surface: an unreadable
    call must fail the suite, not be silently dropped from what the registry
    checks.
    """
    calls, unparseable = _all_bypass_calls()
    assert not unparseable, (
        f"bypass-surface calls this check cannot read: {unparseable}. A shape it "
        "does not recognise used to be skipped in silence, which let an ungated "
        "route be invisible rather than flagged. Use a plain `app`/alias receiver "
        "and a bare endpoint, router or sub-application name, build a sub-router in "
        "main.py with `APIRouter(...)`, or teach this parser the new shape (#14363, #14366, #14415)."
    )
    return calls


def _mount_calls() -> dict[str, ast.Call]:
    """`app.include_router(...)` calls, asserting every one was readable."""
    calls, unparseable = _app_mounts()
    assert not unparseable, (
        f"mount calls this check cannot read: {unparseable}. A shape it does not "
        "recognise used to be skipped in silence, which let an ungated router be "
        "invisible rather than flagged. Mount with a plain router name, or teach "
        "this parser the new shape (#14339)."
    )
    return calls


def _keywords(call: ast.Call) -> set[str]:
    return {kw.arg for kw in call.keywords if kw.arg}


def _is_declared(name: str, declared: str) -> bool:
    """Whether *name* has a line of its own in the registry block: the name first, then ``—``, ``-`` or ``(``.

    A name that only occurs in some other line's text is not declared: ``metrics`` stands in the reason given for
    ``/metrics``, and a sub-application of that name would have passed as declared (#14415).

    A function rather than an inline expression so a test can pin the decision
    itself. Inline, reverting this to a substring check went undetected: the
    whole-word test asserted the technique on its own synthetic string and never
    touched the line that actually decides.
    """
    return bool(re.search(rf"^\s*#\s*{re.escape(name)}\s*[—(-]", declared, re.MULTILINE))
