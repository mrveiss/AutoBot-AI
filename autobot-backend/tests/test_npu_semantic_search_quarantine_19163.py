# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#19163: the NPU engine's retrieval paths that bypass KB.search withhold research-quarantined facts."""

import ast
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from autobot_shared.ssot_config import config
from npu_semantic_search import NPUSemanticSearch

HELD = {"collection": config.research_quarantine_collection}
CASES = {"good": {}, "held": HELD}


def _engine() -> NPUSemanticSearch:
    obj = NPUSemanticSearch.__new__(NPUSemanticSearch)
    obj.collections, obj.collection_names = {}, {"text": "autobot_text_embeddings"}
    return obj


def test_llamaindex_path_withholds_quarantined():
    obj = _engine()
    nodes = [SimpleNamespace(node=SimpleNamespace(text=n, metadata=m, id_=n), score=0.5) for n, m in CASES.items()]
    engine = MagicMock()
    engine.query.return_value = SimpleNamespace(source_nodes=nodes)
    obj.knowledge_base = SimpleNamespace(vector_index=MagicMock(as_query_engine=MagicMock(return_value=engine)))
    assert [r.doc_id for r in asyncio.run(obj._search_with_llamaindex("q", 5))] == ["good"]


def test_batch_chromadb_path_withholds_quarantined():
    obj = _engine()
    ids = list(CASES)
    batch = {"ids": [ids], "documents": [ids], "metadatas": [[CASES[i] for i in ids]], "distances": [[0.1, 0.2]]}
    obj.collections["text"] = SimpleNamespace(query_batch=AsyncMock(return_value=batch))
    results, _ = asyncio.run(obj._batch_chromadb_search([0], [[0.0]], 5, None, "cpu"))[0]
    assert [r.doc_id for r in results] == ["good"]


def test_basic_fallbacks_pass_filters_by_keyword_not_into_the_wrong_slot():
    obj = _engine()
    obj.knowledge_base = SimpleNamespace(vector_store=None, vector_index=None, search=AsyncMock(return_value=[]))
    asyncio.run(obj._perform_vector_search("q", 7, {"a": 1}))
    call = obj.knowledge_base.search.await_args  # KB.search's gate, pinned to the CPU leg (#20940)
    assert call.args == ("q",) and call.kwargs == {"top_k": 7, "filters": {"a": 1}, "hardware_backend": "cpu"}


def test_hybrid_index_path_withholds_quarantined(monkeypatch):
    import npu_semantic_search as mod

    obj = _engine()
    obj._generate_optimized_embedding = AsyncMock(return_value=([0.0], "cpu"))
    monkeypatch.setattr(mod, "require_query_dim", lambda *_: None)
    hits = [SimpleNamespace(content=n, metadata=m, score=0.5, doc_id=n) for n, m in CASES.items()]
    metrics = SimpleNamespace(gpu_utilized=False, query_time_ms=1.0, backend_used=SimpleNamespace(value="faiss"))
    obj.hybrid_search = SimpleNamespace(search=AsyncMock(return_value=(hits, metrics)))
    out, _ = asyncio.run(obj._search_hybrid_index("q", 5, None))
    assert [r.doc_id for r in out] == ["good"]


def test_single_modality_chroma_conversion_withholds_quarantined(monkeypatch):
    import npu_semantic_search as mod

    monkeypatch.setattr(mod, "require_query_dim", lambda *_a, **_k: None)
    obj = _engine()
    ids = list(CASES)
    found = {"ids": [ids], "documents": [ids], "metadatas": [[CASES[i] for i in ids]], "distances": [[0.1, 0.2]]}
    obj.collections["text"] = SimpleNamespace(query=MagicMock(return_value=found))
    results = obj._search_single_modality("text", mod.np.zeros(3), 5, 0.0)
    assert [r.doc_id for r in results] == ["good"]


def _fallback_engine() -> NPUSemanticSearch:
    obj = _engine()
    obj.knowledge_base = SimpleNamespace(vector_store=None, vector_index=None, search=AsyncMock(return_value=[]))
    return obj


def test_error_fallback_goes_through_kb_search_on_the_cpu_leg():
    """The withholding itself is KB.search's: knowledge/quarantine_callers_19144_test.py drives it for real."""
    obj = _fallback_engine()
    asyncio.run(obj._handle_search_error(RuntimeError("x"), "q", 5, None, 0.0))
    assert obj.knowledge_base.search.await_args.kwargs == {"top_k": 5, "filters": None, "hardware_backend": "cpu"}


def _is_kb_search(node: ast.AST) -> bool:
    """True for a ``knowledge_base.search`` attribute reference (``self.`` or bare)."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "search"
        and "knowledge_base" in (getattr(node.value, "attr", None), getattr(node.value, "id", None))
    )


def _pins_cpu(call: ast.Call) -> bool:
    return any(
        k.arg == "hardware_backend" and isinstance(k.value, ast.Constant) and k.value.value == "cpu"
        for k in call.keywords
    )


def _is_getattr_search(node: ast.AST) -> bool:
    """True for ``getattr(<knowledge_base>, "search")`` (#22798)."""
    return (
        isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "getattr"
        and len(node.args) >= 2
        and _is_knowledge_base(node.args[0])
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "search"
    )


def _dotted(node: ast.AST):
    """``self.fn`` / ``fn`` as text for a Name or Attribute chain, else None (#22798)."""
    if isinstance(node, ast.Name) or (isinstance(node, ast.Attribute) and _dotted(node.value)):
        return ast.unparse(node)
    return None


def _target_pairs(target: ast.AST, value: ast.AST) -> list:
    """(dotted name, value) for every leaf of an assignment target, recursing into Tuple/List/Starred.

    A same-length Tuple/List pair is matched element-wise; any other shape binds each leaf to the
    whole value, which over-flags rather than lets a form slip through (#22798).
    """
    if isinstance(target, ast.Starred):
        return _target_pairs(target.value, value)
    if isinstance(target, (ast.Tuple, ast.List)):
        elts = target.elts
        starred = any(isinstance(e, ast.Starred) for e in elts)
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(elts) and not starred:
            return [p for t, v in zip(elts, value.elts) for p in _target_pairs(t, v)]
        return [p for t in elts for p in _target_pairs(t, value)]
    name = _dotted(target)
    return [(name, value)] if name else []


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _scope_nodes(scope: ast.AST) -> list:
    """Every node of one lexical scope; a nested function is listed but not entered (it is its own scope)."""
    out, stack = [], list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return out


def _bindings(nodes: list) -> list:
    """(dotted name, value) for every ``x = v``, ``x: T = v``, ``(x := v)``, unpacking and attribute target."""
    pairs = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            pairs += [p for t in n.targets for p in _target_pairs(t, n.value)]
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value:
            pairs += _target_pairs(n.target, n.value)
    return pairs


def _kb_search_aliases(nodes: list, inherited: frozenset = frozenset()) -> set:
    """Dotted names bound to a KB.search reference in one scope, directly or through aliases, to a fixed point.

    ``inherited`` is what the enclosing scopes bound: a nested function sees it, a sibling function does not.
    """
    pairs, aliases = _bindings(nodes), set(inherited)
    grew = True
    while grew:
        found = {name for name, value in pairs if _refs_kb_search(value, aliases)}
        grew, aliases = not found <= aliases, aliases | found
    return aliases


def _refs_kb_search(node: ast.AST, aliases: set) -> bool:
    if isinstance(node, ast.NamedExpr):
        return _refs_kb_search(node.value, aliases)
    if isinstance(node, (ast.Tuple, ast.List)):
        return any(_refs_kb_search(e, aliases) for e in node.elts)
    return _is_kb_search(node) or _is_getattr_search(node) or (_dotted(node) in aliases)


def _uses_kb_search(call: ast.Call, aliases: set) -> bool:
    """A call to KB.search, or one handed it as a callable, positionally or by keyword (#22798)."""
    handed = [*call.args, *(k.value for k in call.keywords)]
    return _refs_kb_search(call.func, aliases) or any(_refs_kb_search(a, aliases) for a in handed)


def _scope_calls(scope: ast.AST, inherited: frozenset = frozenset()) -> list:
    """KB.search uses in ``scope``, then in each nested function with the aliases this scope bound (#22798)."""
    nodes = _scope_nodes(scope)
    aliases = frozenset(_kb_search_aliases(nodes, inherited))
    calls = [n for n in nodes if isinstance(n, ast.Call) and _uses_kb_search(n, aliases)]
    for n in nodes:
        if isinstance(n, _SCOPES):
            calls += _scope_calls(n, aliases)
    return calls


def _shared_self_aliases(tree: ast.AST) -> set:
    """``self.*`` names bound to KB.search anywhere in the file: instance state is shared by every method."""
    return {n for n in _kb_search_aliases(list(ast.walk(tree))) if n.startswith("self.")}


def _unpinned_kb_search_calls(src: str) -> tuple:
    """(all, unpinned) KB.search uses in ``src``, read from the AST (#21794).

    A use is a direct ``knowledge_base.search(...)`` call, a call that takes ``knowledge_base.search``
    as a callable argument by position or keyword (a retry wrapper, #21799), or a call through a
    local alias of it, resolved within its own function scope; a ``self.*`` alias is shared by every
    method, since the attribute outlives the method that set it (#22798). It is pinned when that call
    carries ``hardware_backend="cpu"`` as a keyword, wherever its arguments wrap.
    """
    tree = ast.parse(src)
    calls = _scope_calls(tree, frozenset(_shared_self_aliases(tree)))
    return calls, [c for c in calls if not _pins_cpu(c)]


def test_the_detector_sees_wrapped_calls_and_flags_unpinned_ones():
    wrapped_pinned = 'await self.knowledge_base.search(\n    q,\n    top_k=5,\n    hardware_backend="cpu",\n)'
    wrapped_unpinned = "await self.knowledge_base.search(\n    q,\n    top_k=5,\n)"
    assert [len(x) for x in _unpinned_kb_search_calls(wrapped_pinned)] == [1, 0]
    assert [len(x) for x in _unpinned_kb_search_calls(wrapped_unpinned)] == [1, 1]
    assert [len(x) for x in _unpinned_kb_search_calls("self.knowledge_base.search(q, top_k=5)")] == [1, 1]
    assert [len(x) for x in _unpinned_kb_search_calls("knowledge_base.search(q, top_k=5)")] == [1, 1]
    as_callable_pinned = 'await retry.execute_async(knowledge_base.search, q, top_k=5, hardware_backend="cpu")'
    as_callable_unpinned = "await retry.execute_async(self.knowledge_base.search, q, top_k=5)"
    assert [len(x) for x in _unpinned_kb_search_calls(as_callable_pinned)] == [1, 0]
    assert [len(x) for x in _unpinned_kb_search_calls(as_callable_unpinned)] == [1, 1]
    assert [len(x) for x in _unpinned_kb_search_calls("retry.execute_async(other.search, q)")] == [0, 0]
    by_kw_pinned = 'await retry.execute_async(func=self.knowledge_base.search, args=(q,), hardware_backend="cpu")'
    by_kw_unpinned = "await retry.execute_async(func=self.knowledge_base.search, args=(q,))"
    assert [len(x) for x in _unpinned_kb_search_calls(by_kw_pinned)] == [1, 0]
    assert [len(x) for x in _unpinned_kb_search_calls(by_kw_unpinned)] == [1, 1]
    aliased_pinned = 'fn = self.knowledge_base.search\nawait fn(q, top_k=5, hardware_backend="cpu")'
    aliased_unpinned = "fn = knowledge_base.search\nawait fn(q, top_k=5)"
    assert [len(x) for x in _unpinned_kb_search_calls(aliased_pinned)] == [1, 0]
    assert [len(x) for x in _unpinned_kb_search_calls(aliased_unpinned)] == [1, 1]
    aliased_handed = "fn = knowledge_base.search\nawait retry.execute_async(fn, q)"
    assert [len(x) for x in _unpinned_kb_search_calls(aliased_handed)] == [1, 1]
    assert [len(x) for x in _unpinned_kb_search_calls("fn = other.search\nfn(q)")] == [0, 0]


def test_the_detector_follows_alias_forms_and_getattr():
    forms = {
        "annotated": "fn: Callable = self.knowledge_base.search\nawait fn(q{})",
        "walrus": "if (fn := self.knowledge_base.search):\n    await fn(q{})",
        "chained": "fn = knowledge_base.search\ng = fn\nawait g(q{})",
        "chained_deep": "a = knowledge_base.search\nb = a\nc = b\nawait c(q{})",
        "getattr": 'await getattr(self.knowledge_base, "search")(q{})',
        "getattr_alias": 'fn = getattr(knowledge_base, "search")\nawait fn(q{})',
    }
    for name, form in forms.items():
        pinned = _unpinned_kb_search_calls(form.format(', hardware_backend="cpu"'))
        unpinned = _unpinned_kb_search_calls(form.format(""))
        assert [len(x) for x in pinned] == [1, 0], name
        assert [len(x) for x in unpinned] == [1, 1], name
    for negative in (
        "fn: Callable = other.search\nawait fn(q)",
        "if (fn := other.search):\n    await fn(q)",
        "fn = other.search\ng = fn\nawait g(q)",
        'await getattr(self.other, "search")(q)',
        'await getattr(self.knowledge_base, "add")(q)',
    ):
        assert [len(x) for x in _unpinned_kb_search_calls(negative)] == [0, 0], negative


def test_an_alias_binds_only_within_its_own_function_scope():
    pinned = 'async def a(self, q):\n    fn = self.knowledge_base.search\n    await fn(q, hardware_backend="cpu")\n'
    sibling = "async def b(fn, q):\n    await fn(q)\n"
    assert [len(x) for x in _unpinned_kb_search_calls(pinned + sibling)] == [1, 0]
    nested = "async def a(self, q):\n    fn = self.knowledge_base.search\n    async def inner():\n        await fn(q)\n"
    assert [len(x) for x in _unpinned_kb_search_calls(nested)] == [1, 1]
    chained = "async def a(self, q):\n    fn = knowledge_base.search\n    g = fn\n    await g(q)\n"
    assert [len(x) for x in _unpinned_kb_search_calls(chained)] == [1, 1]


def test_a_self_attribute_alias_binds_across_methods():
    src = (
        "class C:\n    def __init__(self):\n        self.fn = self.knowledge_base.search\n"
        "    async def run(self, q):\n        await self.fn(q{})\n"
    )
    assert [len(x) for x in _unpinned_kb_search_calls(src.format(""))] == [1, 1]
    assert [len(x) for x in _unpinned_kb_search_calls(src.format(', hardware_backend="cpu"'))] == [1, 0]
    local = "class C:\n    def a(self):\n        fn = self.knowledge_base.search\n    def b(self, q):\n        fn(q)\n"
    assert [len(x) for x in _unpinned_kb_search_calls(local)] == [0, 0]


def test_the_detector_follows_unpacking_and_attribute_aliases():
    forms = {
        "tuple": "a, b = self.knowledge_base.search, x\nawait a(q{})",
        "tuple_second": "a, b = x, knowledge_base.search\nawait b(q{})",
        "nested": "(a, (b, c)) = (x, (y, knowledge_base.search))\nawait c(q{})",
        "starred": "a, *b = knowledge_base.search, x, y\nawait a(q{})",
        "attribute": "self.fn = self.knowledge_base.search\nawait self.fn(q{})",
        "attribute_chain": "self.fn = knowledge_base.search\ng = self.fn\nawait g(q{})",
        "attribute_handed": "self.fn = knowledge_base.search\nawait retry.execute_async(self.fn, q{})",
    }
    for name, form in forms.items():
        pinned = _unpinned_kb_search_calls(form.format(', hardware_backend="cpu"'))
        unpinned = _unpinned_kb_search_calls(form.format(""))
        assert [len(x) for x in pinned] == [1, 0], name
        assert [len(x) for x in unpinned] == [1, 1], name
    for negative in (
        "a, b = self.knowledge_base.search, x\nawait b(q)",
        "a, b = x, knowledge_base.search\nawait a(q)",
        "self.fn = other.search\nawait self.fn(q)",
        "self.fn = knowledge_base.search\nawait self.other(q)",
        "a, b = other.search, y\nawait a(q)",
    ):
        assert [len(x) for x in _unpinned_kb_search_calls(negative)] == [0, 0], negative


_HELPERS = ("cpu_search", "cpu_search_or_error")


def _is_knowledge_base(node: ast.AST) -> bool:
    """True for ``self.knowledge_base`` or a bare ``knowledge_base`` (the receiver a helper must be given)."""
    return getattr(node, "attr", None) == "knowledge_base" or getattr(node, "id", None) == "knowledge_base"


_HELPER_MODULE = "npu_cpu_fallback"


def _helper_scope(tree: ast.AST) -> tuple:
    """(function names, module aliases) through which ``npu_cpu_fallback``'s helpers are reachable (#22798).

    A bare helper name counts unless it was imported from another module; ``from npu_cpu_fallback import x as y``
    adds ``y``; ``import npu_cpu_fallback as m`` (or ``from pkg import npu_cpu_fallback as m``) adds ``m``.
    """
    funcs, mods, foreign = set(_HELPERS), {_HELPER_MODULE}, set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods.update(a.asname for a in n.names if a.asname and a.name.split(".")[-1] == _HELPER_MODULE)
        elif isinstance(n, ast.ImportFrom):
            home = (n.module or "").split(".")[-1] == _HELPER_MODULE
            for a in n.names:
                if a.name == _HELPER_MODULE and a.asname:
                    mods.add(a.asname)
                elif a.name in _HELPERS:
                    (funcs if home else foreign).add(a.asname or a.name)
    return funcs - foreign, mods


def _is_helper_call(call: ast.Call, funcs: set, mods: set) -> bool:
    f = call.func
    if isinstance(f, ast.Name):
        named = f.id in funcs
    else:
        named = isinstance(f, ast.Attribute) and f.attr in _HELPERS and getattr(f.value, "id", None) in mods
    given = bool(call.args) and _is_knowledge_base(call.args[0])
    return named and (given or any(k.arg == "knowledge_base" and _is_knowledge_base(k.value) for k in call.keywords))


def _helper_calls(src: str) -> int:
    """Calls to the CPU-leg helpers (``cpu_search`` / ``cpu_search_or_error``, resolved to their module) in ``src``."""
    tree = ast.parse(src)
    funcs, mods = _helper_scope(tree)
    return sum(1 for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_helper_call(n, funcs, mods))


def test_the_helper_floor_resolves_import_aliases():
    plain = "from npu_cpu_fallback import cpu_search\nawait cpu_search(self.knowledge_base, q, 5, None)"
    aliased = "from npu_cpu_fallback import cpu_search_or_error as cse\nawait cse(self.knowledge_base, q, 5, None, e)"
    module = "import npu_cpu_fallback as fb\nawait fb.cpu_search(knowledge_base, q, 5, None)"
    assert [_helper_calls(x) for x in (plain, aliased, module)] == [1, 1, 1]
    assert _helper_calls("from other import cse\nawait cse(self.knowledge_base, q)") == 0
    assert _helper_calls("await cpu_search(self.other_store, q, 5, None)") == 0
    assert _helper_calls("await cpu_search(q, self.knowledge_base)") == 0


def test_the_helper_floor_resolves_the_imported_module():
    other_mod = "import other as fb\nawait fb.cpu_search(self.knowledge_base, q, 5, None)"
    other_fn = "from other import cpu_search as cse\nawait cse(self.knowledge_base, q, 5, None)"
    other_bare = "from other import cpu_search\nawait cpu_search(self.knowledge_base, q, 5, None)"
    pkg_mod = "from pkg import npu_cpu_fallback as fb\nawait fb.cpu_search(self.knowledge_base, q, 5, None)"
    assert [_helper_calls(x) for x in (other_mod, other_fn, other_bare, pkg_mod)] == [0, 0, 0, 1]


def test_the_helper_floor_counts_the_keyword_form():
    kw = "await cpu_search(knowledge_base=self.knowledge_base, query=q, top_k=5, filters=None)"
    kw_late = "await cpu_search_or_error(q, 5, None, knowledge_base=knowledge_base)"
    assert [_helper_calls(kw), _helper_calls(kw_late)] == [1, 1]
    assert _helper_calls("await cpu_search(knowledge_base=self.other_store, query=q)") == 0
    assert _helper_calls("await cpu_search(q, 5, None, other=self.knowledge_base)") == 0


def test_npu_module_calls_kb_search_only_on_the_cpu_leg():
    """#20940: an unpinned ``KB.search`` dispatches back into this NPU engine and recurses.

    The KB.search references live in ``npu_cpu_fallback`` (#21799); the engine reaches them through
    its two legs, so the guard follows the code: every reference in both modules is pinned to cpu.
    """
    import inspect

    import npu_cpu_fallback as fallback
    import npu_semantic_search as mod

    engine_src = inspect.getsource(mod)
    engine_refs, engine_unpinned = _unpinned_kb_search_calls(engine_src)
    # Two legs (primary and fallback); ">=" so a new leg does not break the floor.
    assert _helper_calls(engine_src) >= 2, "an engine leg stopped going through the CPU helpers"
    assert engine_refs == [], "the engine must reach KB.search only through npu_cpu_fallback"
    refs, unpinned = _unpinned_kb_search_calls(inspect.getsource(fallback))
    assert len(refs) >= 1, "the pinned KB.search reference vanished or the detector is blind"
    assert engine_unpinned == [] and unpinned == []


class _SearchSpy:
    """A knowledge_base whose ``search`` records every call; fails ``fail_first`` times before answering."""

    vector_store = None
    vector_index = None

    def __init__(self, fail_first: int = 0):
        self.calls, self._fail_first = [], fail_first

    async def search(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if len(self.calls) <= self._fail_first:
            raise ConnectionError("transient")
        return []


def _drive_unavailable(obj):
    asyncio.run(obj._perform_vector_search("q", 4, {"a": 1}))


def _drive_error_fallback(obj):
    asyncio.run(obj._handle_search_error(RuntimeError("npu"), "q", 4, None, 0.0))


def test_runtime_spy_pins_every_kb_search_call_to_the_cpu_leg(monkeypatch):
    """Runtime twin of the static detector: covers every binding shape by construction. #22798."""
    import npu_cpu_fallback as fallback

    policy = fallback.RetryPolicy(max_attempts=3, base_delay=0, retryable_exceptions=fallback.RETRYABLE_EXCEPTIONS)
    monkeypatch.setattr(fallback, "_POLICY", policy)
    paths = [(_drive_unavailable, 0, 1), (_drive_error_fallback, 0, 1), (_drive_error_fallback, 1, 2)]
    total = 0
    for drive, fail_first, expected in paths:
        obj, spy = _engine(), _SearchSpy(fail_first)
        obj.knowledge_base = spy
        drive(obj)
        assert len(spy.calls) == expected, (drive.__name__, fail_first)
        assert all(kw.get("hardware_backend") == "cpu" for _, kw in spy.calls), (drive.__name__, fail_first)
        total += len(spy.calls)
    assert total >= 1, "an empty run must not pass"
