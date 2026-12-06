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


def _unpinned_kb_search_calls(src: str) -> tuple:
    """(all, unpinned) KB.search uses in ``src``, read from the AST (#21794).

    A use is a direct ``knowledge_base.search(...)`` call, or a call that takes
    ``knowledge_base.search`` as a callable argument (a retry wrapper, #21799). It is pinned when
    that call carries ``hardware_backend="cpu"`` as a keyword, wherever its arguments wrap.
    """
    calls = [
        n
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call) and (_is_kb_search(n.func) or any(_is_kb_search(a) for a in n.args))
    ]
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


def _helper_calls(src: str) -> int:
    """Calls to the CPU-leg helpers ``cpu_search`` / ``cpu_search_or_error`` in ``src``."""
    return sum(
        1
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) in ("cpu_search", "cpu_search_or_error")
    )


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
