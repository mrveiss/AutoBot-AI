# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent orchestration reads the KB as the verified triggering user, else nothing (#19591, #16665)."""

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.agent_orchestration.agent_execution import AgentExecutor
from agents.agent_orchestration.reading_user import reading_user
from agents.agent_orchestration.types import AgentType
from agents.kb_librarian_agent import KBLibrarianAgent
from testkit.read_path_fakes_16665 import PRIVATE_A, PRIVATE_B, SHARED, FakeKB

BACKEND = Path(__file__).resolve().parents[2]


def _librarian() -> KBLibrarianAgent:
    agent = object.__new__(KBLibrarianAgent)
    agent.knowledge_base, agent.enabled = FakeKB(), True
    agent.max_results, agent.similarity_threshold, agent.auto_summarize = 5, 0.0, False
    return agent


def _executor(rag=None) -> AgentExecutor:
    executor = object.__new__(AgentExecutor)
    librarian = _librarian()
    executor._get_kb_librarian = lambda: librarian
    executor._get_rag_agent = lambda: rag
    executor._specialized_getters = {}
    return executor


def _rag_recorder():
    rag = MagicMock()
    rag.process_document_query = AsyncMock(side_effect=lambda req, docs, ctx: {"docs": docs})
    return rag


async def _retrieve(user_id, context=None):
    return await _executor()._execute_single_agent(AgentType.KNOWLEDGE_RETRIEVAL, "q", context, None, user_id)


async def _rag(user_id, context=None):
    return await _executor(_rag_recorder())._execute_single_agent(AgentType.RAG, "q", context, None, user_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [_retrieve, _rag])
async def test_the_triggering_user_gets_their_facts_and_never_anothers(run):
    text = repr(await run("alice"))
    assert PRIVATE_A in text and SHARED in text
    assert PRIVATE_B not in text
    assert PRIVATE_A not in repr(await run("bob"))


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [_retrieve, _rag])
async def test_with_no_user_the_librarian_still_denies(run):
    text = repr(await run(None))
    assert not any(fact in text for fact in (PRIVATE_A, PRIVATE_B, SHARED))


@pytest.mark.asyncio
async def test_a_user_named_in_context_is_never_trusted():
    text = repr(await _retrieve(None, context={"user_id": "alice", "metadata": {"user_id": "alice"}}))
    assert PRIVATE_A not in text


@pytest.mark.asyncio
async def test_the_multi_agent_secondary_step_reads_as_the_same_user():
    executor = _executor()
    routing = {"primary_agent": AgentType.KNOWLEDGE_RETRIEVAL, "secondary_agents": [AgentType.KNOWLEDGE_RETRIEVAL]}
    executor._synthesize_multi_agent_results = AsyncMock(side_effect=lambda p, s, r: {"p": p, "s": s})
    executor.router = MagicMock(adapt_request_for_secondary=lambda *a: "q2")

    text = repr(await executor._execute_multi_agent(routing, "q", None, None, "alice"))

    assert text.count(PRIVATE_A) >= 2 and PRIVATE_B not in text


@pytest.mark.parametrize("value", [None, "", "   ", 7, {"id": "a"}])
def test_reading_user_is_the_verified_string_or_nobody(value):
    assert reading_user(value) is None


def test_reading_user_keeps_a_real_user():
    assert reading_user("alice") == "alice"


@pytest.mark.asyncio
async def test_an_a2a_peer_is_not_a_local_user_so_the_librarian_gets_none():
    from a2a import task_executor

    coordinator = MagicMock(process_request=AsyncMock(return_value={"status": "refused"}))
    manager = MagicMock()
    hostile = {"user_id": "alice"}
    with (
        patch("agents.agent_orchestration.get_distributed_agent_coordinator", return_value=coordinator),
        patch.object(task_executor, "_report_capability_refusal"),
        patch.object(task_executor, "_scrub_inbound", return_value="q"),
        patch.object(task_executor, "_abort_if_cancelled", AsyncMock(return_value=False)),
    ):
        await task_executor._execute_claimed("t1", "q", hostile, 0.6, "peer", manager)

    assert coordinator.process_request.await_args.kwargs.get("user_id") is None


#: ``get_context_for_question`` and ``quick_fact_lookup`` forward ``user_id``, so their callers are scanned too.
KB_METHODS = {"process_query", "search_knowledge", "answer_question", "get_context_for_question", "quick_fact_lookup"}
#: ``_register_specialized_handlers`` calls the data-analysis, translation, ... agents as
#: ``g().process_query``: LLM-prompt agents with no KB read, so no user to name (checked in #19591).
NON_KB_FUNCTIONS = {"_register_specialized_handlers"}
#: ``api/ai_stack_integration.py`` calls the external AI-stack client's own ``search_knowledge``.
#: The seven modality agents define their own LLM-prompt ``process_query`` and never touch the KB.
NON_KB_FILES = {"api/ai_stack_integration.py"} | {
    f"agents/{name}_agent.py"
    for name in (
        "data_analysis",
        "translation",
        "sentiment_analysis",
        "code_generation",
        "audio_processing",
        "summarization",
        "image_analysis",
    )
}
EXPECTED_FILES = {
    "agents/agent_orchestration/reading_user.py",
    "agents/kb_librarian_agent.py",
    "api/kb_librarian.py",
    "api/workflow_librarian_step.py",
    "agents/knowledge_retrieval_agent.py",
}


def _parents(tree: ast.AST) -> dict:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _enclosing_function(node: ast.AST, parents: dict) -> str | None:
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return None


def _names_a_method(parent: ast.AST | None) -> bool:
    """True if a string constant is used to look a method up (``getattr``, ``partial``, an action table)."""
    if isinstance(parent, ast.keyword):
        return parent.arg in {"handler_method", "method_name"}
    if isinstance(parent, ast.Call):
        return ast.unparse(parent.func).split(".")[-1] in {"getattr", "hasattr", "partial", "methodcaller"}
    return False


#: The only callees whose result may be passed as ``user_id=``: each derives the identity from verified
#: input (#19815). Request/context data (``ctx["user_id"]``, ``request.user_id``) is the caller's to forge.
#: ``caller_reader`` returns a ``KbReader`` (not a string); it is accepted by name because it 401s when the
#: reader is unresolved. ``request_user_id`` reads the producer-only ``request.user_id`` (never ``metadata``).
VERIFIED_USER_SOURCES = {"reading_user", "caller_reader", "request_user_id"}


def _enclosing_def(node: ast.AST, parents: dict) -> ast.AST | None:
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node
    return None


def _params(func: ast.AST | None) -> set:
    if func is None:
        return set()
    a = func.args
    return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}


def _binds(target: ast.AST, name: str) -> bool:
    return any(isinstance(t, ast.Name) and t.id == name for t in ast.walk(target))


def _local_values(func: ast.AST | None, name: str) -> list | None:
    """Every value assigned to local *name* in *func*; None if any binding is not a plain assignment."""
    values = []
    for n in ast.walk(func) if func else []:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
            values.append(n.value)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr, ast.For)) and _binds(n.target, name):
            return None
    return values


def _verified(value: ast.AST, func: ast.AST | None, depth: int = 0) -> bool:
    """True if *value* is None, a verified-identity helper's result, a parameter, or a local built only from those."""
    if isinstance(value, ast.Constant):
        return value.value is None
    if isinstance(value, ast.Call):
        return ast.unparse(value.func).split(".")[-1] in VERIFIED_USER_SOURCES
    if not isinstance(value, ast.Name) or depth >= 3:
        return False
    found = _local_values(func, value.id)
    if found is None:
        return False
    if not found:
        return value.id in _params(func)  # forwarded: the caller's own call is scanned in turn
    return all(_verified(v, func, depth + 1) for v in found)


def _user_is_verified(call: ast.Call, parents: dict) -> bool:
    """True if *call* passes ``user_id=`` and its value comes from a verified source (#19815)."""
    values = [k.value for k in call.keywords if k.arg == "user_id"]
    return len(values) == 1 and _verified(values[0], _enclosing_def(call, parents))


def _scan(path: Path):
    """(calls, indirect) for *path*: KB-method calls as (line, has_user_id), and non-call references."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = _parents(tree)
    calls, indirect = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in KB_METHODS:
            parent = parents.get(node)
            if isinstance(parent, ast.Call) and parent.func is node:
                if _enclosing_function(node, parents) in NON_KB_FUNCTIONS:
                    continue
                calls.append((node.lineno, _user_is_verified(parent, parents)))
            elif not isinstance(parent, ast.FunctionDef):
                indirect.append(node.lineno)
        elif isinstance(node, ast.Constant) and node.value in KB_METHODS and _names_a_method(parents.get(node)):
            indirect.append(node.lineno)  # getattr(x, "process_query"), partial(...), handler_method="..."
    return calls, indirect


def _production_files(root: Path):
    return [
        p
        for p in root.rglob("*.py")
        if not p.name.endswith("_test.py") and not p.name.startswith(("test_", "conftest"))
    ]


def _def_names(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_every_librarian_call_in_the_backend_names_its_user_with_no_skips():
    files, bare, indirect = set(), [], []
    for path in _production_files(BACKEND):
        rel = path.relative_to(BACKEND).as_posix()
        if rel in NON_KB_FILES:
            continue
        calls, refs = _scan(path)
        if calls or refs:
            files.add(rel)
        bare += [f"{rel}:{line}" for line, ok in calls if not ok]
        indirect += [f"{rel}:{line}" for line in refs]
    assert not bare, f"KB librarian call without a verified user_id=: {bare}"
    assert not indirect, f"KB librarian method reached indirectly (alias/getattr/partial): {indirect}"
    assert files == EXPECTED_FILES, f"call-site files changed: +{files - EXPECTED_FILES} -{EXPECTED_FILES - files}"


def test_agent_orchestration_reaches_the_librarian_only_through_the_one_helper():
    orchestration = Path(__file__).parent
    direct = [
        f"{p.name}:{line}"
        for p in _production_files(orchestration)
        if p.name != "reading_user.py"
        for line, _ in _scan(p)[0]
    ]
    assert not direct, f"call the librarian through reading_user.librarian_query: {direct}"


@pytest.mark.asyncio
async def test_specialized_handlers_stamp_the_verified_user_not_a_caller_one():
    """#22603: modality agents get the verified user in their context; a caller-written one is overwritten."""
    from memory.session_binding import TRUSTED_USER_KEY

    agent = MagicMock()
    agent.process_query = AsyncMock(return_value={})
    executor = _executor()
    executor._specialized_getters = {"summarization": lambda: agent}
    handlers: dict = {}
    hostile = {"session_id": "s", TRUSTED_USER_KEY: "mallory"}

    executor._register_specialized_handlers(handlers, "q", hostile, "alice")
    await handlers[AgentType.SUMMARIZATION]()
    assert agent.process_query.await_args.args[1][TRUSTED_USER_KEY] == "alice"

    executor._register_specialized_handlers(handlers, "q", hostile, None)
    await handlers[AgentType.SUMMARIZATION]()
    assert TRUSTED_USER_KEY not in agent.process_query.await_args.args[1]


def _scan_source(tmp_path: Path, source: str) -> list:
    path = tmp_path / "site.py"
    path.write_text(source, encoding="utf-8")
    return [ok for _, ok in _scan(path)[0]]


@pytest.mark.parametrize(
    "source",
    [
        'async def f(ctx, a):\n    return await a.process_query("q", user_id=ctx["user_id"])\n',
        'async def f(request, a):\n    return await a.search_knowledge("q", user_id=request.user_id)\n',
        'async def f(ctx, a):\n    u = ctx["user_id"]\n    return await a.answer_question("q", user_id=u)\n',
        'async def f(a):\n    return await a.process_query("q")\n',
        'async def f(a, u):\n    u = other()\n    return await a.process_query("q", user_id=u)\n',
    ],
)
def test_a_user_id_from_request_or_context_data_is_flagged(tmp_path, source):
    assert _scan_source(tmp_path, source) == [False]


@pytest.mark.parametrize(
    "source",
    [
        'async def f(a, u):\n    return await a.process_query("q", user_id=reading_user(u))\n',
        'async def f(a):\n    return await a.process_query("q", user_id=None)\n',
        'async def f(a, user):\n    u = caller_reader(user)\n    return await a.process_query("q", user_id=u)\n',
        'async def f(a, user_id):\n    return await a.process_query("q", user_id=user_id)\n',
    ],
)
def test_a_verified_none_or_forwarded_user_id_is_accepted(tmp_path, source):
    assert _scan_source(tmp_path, source) == [True]
