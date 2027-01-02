# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A timeout around an asyncio child's ``communicate()`` or ``wait()`` stops the child (#23741).

``asyncio.wait_for(process.communicate(), timeout=...)`` cancels the wait, not the child. The sibling guard
(#20924) finds a hand-rolled ``.kill()`` in a timeout handler, so it cannot see a handler with no kill at all:
54 sites reported the timeout and left the child running. `autobot_shared.subprocess_reap.communicate_or_kill`
and ``wait_or_kill`` are the bounded waits that stop it.

**What this detects:** in non-test source, every ``<anything>.communicate(...)`` or ``<anything>.wait(...)`` inside
the first argument of a ``wait_for(...)`` or the body of an ``async with ... timeout(...)`` / ``timeout_at(...)``,
unless a ``finally``, or the first ``except`` that catches the timeout, of an enclosing ``try`` in the same function
reaches one of ``_STOPPERS``, directly or through functions of the same file. Inside a ``timeout(...)`` block the wait
ends with ``CancelledError``, so a ``try`` in the block counts only by its ``finally`` or a handler for that.
The receiver's type is not known, so an ``Event.wait()`` is a hit too and is allow-listed with its reason; the count per entry is exact.

**What it does not detect:** a wait inside a function that is itself passed to ``wait_for``
(``wait_for(self._collect(proc), ...)``), a coroutine stored in a variable first, ``asyncio.wait({...}, timeout=...)``,
a timeout on reading a child's stream, and a handler that names a stopper but does not reach it at run time. A helper
is matched by its bare name, so another object's method with the name of a function here counts as that function. An
``except`` that names a constant (``except _TIMEOUT_ERRORS:``) is not read as catching a timeout, so it is reported.

The population is derived twice, from the syntax tree and from the token text, and compared (RATCHET_BASELINES.md).
"""

from __future__ import annotations

import ast
import functools
import io
import re
import tokenize
from collections import Counter
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests.asyncio_subprocess_kill_goes_through_reap_test import _ROOTS, _all_python
from repo_tests.asyncio_subprocess_kill_goes_through_reap_test import _source_files as _non_test_sources

from tools.lint import _parse_cache as parse_cache

_ROOT = repo_root()
_WAITS = frozenset({"communicate", "wait"})
_DEADLINES = frozenset({"timeout", "timeout_at"})
_STOPPERS = frozenset({"kill_and_reap", "kill_reap_and_drain", "communicate_or_kill", "wait_or_kill"})
_TEXT_WAIT = re.compile(r"\bwait_for \( (?:[\w. ]+ \( )?[\w.\[\] ]+ \. (?:communicate|wait) \(")
_CATCHES_TIMEOUT = frozenset({"TimeoutError", "Exception", "BaseException"})
_CATCHES_CANCEL = frozenset({"CancelledError", "BaseException"})
_CATCHES_ANOTHER = frozenset({"Exception", "BaseException"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SKIP_TOKENS = {tokenize.COMMENT, tokenize.STRING, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT}

Key = tuple[str, str, str]  # (file, enclosing function, the wait's stripped source line)

_EVENT = "an asyncio.Event, not a child"
#: Waits that need no stop on their timeout: (file, function, line, count, why). The count is exact.
_ALLOWED_ROWS = (
    (
        "autobot-backend/agents/interactive_terminal_agent.py",
        "wait_for_completion",
        "await asyncio.wait_for(self.process.wait(), timeout=timeout)",
        1,
        "the terminal session outlives one bounded wait by design; cleanup() stops it",
    ),
    (
        "autobot-backend/api/codebase_analytics/subprocess_runner.py",
        "_wait_with_watchdog",
        "return await asyncio.wait_for(proc.wait(), timeout=_SUBPROCESS_WATCHDOG_INTERVAL)",
        1,
        "the watchdog's polling tick; a worker that stops making progress is killed through kill_and_reap",
    ),
    (
        "autobot-backend/events/live_relay.py",
        "_settle_owed",
        "await asyncio.wait_for(self._wake.wait(), delay)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/events/live_relay.py",
        "_watch",
        "await asyncio.wait_for(self._answered.wait(), LIVE_RELAY_PING_WAIT_SECONDS)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/knowledge/search_components/keyword_search.py",
        "_wait_for_next_refresh",
        "await asyncio.wait_for(self._flush.wait(), delay)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/llc/notifications/router.py",
        "_run",
        "await asyncio.wait_for(self._stop_event.wait(), timeout=_RECONNECT_DELAY)",
        1,
        _EVENT,
    ),
    (
        "autobot_shared/poll_loop_scheduler.py",
        "_wait_between_polls",
        "await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/llc/sync/outbound_sync.py",
        "_leader_loop",
        "await asyncio.wait_for(asyncio.shield(self._stop_event.wait()), timeout=sleep_s)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/security_layer.py",
        "_wait_for_approval_response",
        "await asyncio.wait_for(approval_event.wait(), timeout=300)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/captcha_human_loop.py",
        "_wait_for_human_resolution",
        "await asyncio.wait_for(resolution_event.wait(), timeout=remaining)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/log_forwarding/cli.py",
        "_forward_until_interrupted",
        "await asyncio.wait_for(stop.wait(), 1.0)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/log_forwarding/service.py",
        "_supervise",
        "await asyncio.wait_for(self._closing.wait(), TimingConstants.SHORT_DELAY)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/log_forwarding/sources.py",
        "_tail",
        "await asyncio.wait_for(self._stopping.wait(), _POLL_S)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/log_forwarding/worker.py",
        "_deliver",
        "await asyncio.wait_for(self._stopping.wait(), config.retry_delay)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/workflow_automation/concurrent_limiter.py",
        "_enqueue",
        "await asyncio.wait_for(entry.ready_event.wait(), timeout=_ACQUIRE_TIMEOUT_SECONDS)",
        1,
        _EVENT,
    ),
    (
        "autobot-backend/services/workflow_automation/executor.py",
        "wait_for_plan_approval",
        "await asyncio.wait_for(approval_event.wait(), timeout=timeout_seconds)",
        1,
        _EVENT,
    ),
    (
        "autobot-slm-backend/api/_tree_copies.py",
        "_stopped",
        "await asyncio.wait_for(use.ended.wait(), timeout=GRACE_SECONDS)",
        1,
        _EVENT,
    ),
    (
        "autobot-slm-backend/api/_tree_copies.py",
        "_start_writing",
        "await asyncio.wait_for(uses[0].ended.wait(), timeout=deadline - asyncio.get_running_loop().time())",
        1,
        _EVENT,
    ),
    (
        "autobot_shared/subprocess_reap.py",
        "_wait_leader",
        "await asyncio.wait_for(process.wait(), timeout=grace)",
        1,
        "the reaper's own wait for a child it has already signalled",
    ),
)  # fmt: skip
_ALLOWED: Counter[Key] = Counter({(f, q, t): n for f, q, t, n, _why in _ALLOWED_ROWS})


def _source_files(root: Path) -> list[str]:
    """Defined here, not imported: the reach record files a declaration under the module of its ``discover``."""
    return _non_test_sources(root)


#: {file: (tree count, text count)} where the text search cannot see a wait: here it sits inside a ``gather(...)``.
_TREE_ONLY = {"autobot-backend/utils/bounded_subprocess.py": (1, 0)}

REACH = declare(
    "asyncio-subprocess-timeout-stops-child",
    discover=_source_files,
    reference=_all_python,
    min_fraction=0.3,
    what="non-test python source",
    roots=_ROOTS,
)


def _name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _called(nodes: list) -> set[str]:
    return {_name(c) for node in nodes for c in ast.walk(node) if isinstance(c, ast.Call)}


def _reaches_a_stopper(names: set[str], functions: dict[str, set[str]]) -> bool:
    """Whether one of *names* is a stopper, or a function of this file that leads to one."""
    todo, seen = set(names), set()
    while todo:
        name = todo.pop()
        if name in _STOPPERS:
            return True
        if name not in seen:
            seen.add(name)
            todo |= functions.get(name, set())
    return False


def _ancestry(node: ast.AST, parents: dict) -> list[tuple[ast.AST, ast.AST]]:
    """(child, parent) steps from *node* up to and including its enclosing function."""
    steps = []
    while node in parents:
        steps.append((node, parents[node]))
        node = parents[node]
        if isinstance(node, (*_FUNCTIONS, ast.Lambda)):
            break
    return steps


def _catching(node: ast.Try, caught_as: frozenset[str]) -> list[ast.ExceptHandler]:
    """The first handler of *node* that catches an error known as one of *caught_as*; an empty set is no error."""

    def catches(handler: ast.ExceptHandler) -> bool:
        kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        return any(k is None or getattr(k, "attr", getattr(k, "id", "")) in caught_as for k in kinds)

    return [h for h in node.handlers if caught_as and catches(h)][:1]


def _passed_on(handler: ast.ExceptHandler, caught_as: frozenset[str]) -> frozenset[str]:
    """What an outer ``try`` sees after *handler*: the same error, another one it raised, or none."""
    last = handler.body[-1]
    if not isinstance(last, ast.Raise):
        return frozenset()
    same = last.exc is None or (isinstance(last.exc, ast.Name) and last.exc.id == handler.name)
    return caught_as if same else _CATCHES_ANOTHER


def _in_wait_for(child: ast.AST, parent: ast.AST) -> bool:
    if not (isinstance(parent, ast.Call) and _name(parent) == "wait_for"):
        return False
    return child in parent.args[:1] or any(k is child and k.arg == "fut" for k in parent.keywords)


def _has_deadline(child: ast.AST, parent: ast.AST) -> bool:
    if _in_wait_for(child, parent):
        return True
    if isinstance(parent, ast.AsyncWith) and child in parent.body:
        contexts = [item.context_expr for item in parent.items]
        return any(isinstance(c, ast.Call) and _name(c) in _DEADLINES for c in contexts)
    return False


def _guards(steps: list[tuple[ast.AST, ast.AST]]) -> list[list]:
    """What each enclosing ``try`` runs on the timeout, which is a cancellation until the deadline's own block ends.

    Read from the inside out: after a handler that swallows the error, an outer ``try`` runs only its ``finally``.
    """
    guards, caught_as = [], _CATCHES_CANCEL
    for child, parent in steps:
        if caught_as == _CATCHES_CANCEL and _has_deadline(child, parent):
            caught_as = _CATCHES_TIMEOUT
        if isinstance(parent, ast.Try) and child in parent.body:
            handlers = _catching(parent, caught_as)
            guards.append(handlers + parent.finalbody)
            caught_as = _passed_on(handlers[0], caught_as) if handlers else caught_as
    return guards


def _calls_by_function(tree: ast.AST) -> dict[str, set[str]]:
    """{function: what it calls}; functions that share a name keep only the calls they all make."""
    calls: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, _FUNCTIONS):
            calls[node.name] = _called([node]) & calls.get(node.name, _called([node]))
    return calls


def timed_waits(source: str, bounds=_has_deadline) -> list[tuple[str, str, bool]]:
    """(enclosing function, stripped line, whether its timeout path stops the child) of each bounded wait."""
    tree, lines = parse_cache.parse(source), source.splitlines()
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    functions = _calls_by_function(tree)
    found = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in _WAITS):
            continue
        steps = _ancestry(call, parents)
        if not any(bounds(child, parent) for child, parent in steps):
            continue
        stopped = any(_reaches_a_stopper(_called(g), functions) for g in _guards(steps))
        owner = next((p.name for _, p in steps if isinstance(p, _FUNCTIONS)), "<module>")
        found.append((owner, lines[call.lineno - 1].strip(), stopped))
    return found


def text_count(source: str) -> int:
    """How many ``wait_for(<x>.communicate|wait(`` the token text holds, strings and comments dropped."""
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return len(_TEXT_WAIT.findall(" ".join(t.string for t in tokens if t.type not in _SKIP_TOKENS)))


def _scan(root: Path, rels) -> tuple[Counter, dict[str, tuple[int, int]]]:
    """(waits whose child is not stopped, {file: (tree, text) count of ``wait_for`` waits where the two differ})."""
    unstopped: Counter = Counter()
    disagree: dict[str, tuple[int, int]] = {}
    for rel in rels:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if not any(word in text for word in ("wait_for", "timeout(", "timeout_at(")):
            continue
        waits = timed_waits(text)
        unstopped.update((rel, owner, line) for owner, line, stopped in waits if not stopped)
        counts = (len(timed_waits(text, _in_wait_for)), text_count(text))
        if counts[0] != counts[1]:
            disagree[rel] = counts
    return unstopped, disagree


@functools.cache
def _live() -> tuple[Counter, dict[str, tuple[int, int]]]:
    examined = REACH.examined(_ROOT)
    result = _scan(_ROOT, examined)
    REACH.completed(len(examined), _ROOT)
    return result


def test_every_bounded_wait_on_a_child_stops_it_on_timeout():
    grown = _live()[0] - _ALLOWED
    assert not grown, (
        f"a timeout here leaves the child running: {dict(grown)}. Wait with `communicate_or_kill(proc, timeout=...)` or "
        "`wait_or_kill(proc, timeout=...)` from autobot_shared.subprocess_reap: they stop the child and re-raise "
        "(#23741). A wait on something other than a child goes in _ALLOWED_ROWS with its reason."
    )


def test_no_allowed_wait_is_stale():
    stale = _ALLOWED - _live()[0]
    assert not stale, f"allowed waits no longer found: {dict(stale)}. Delete or lower the entries."


def test_the_two_derivations_agree():
    """(tree count, text count) per file: a difference means one of the two detectors stopped seeing a form."""
    assert _live()[1] == _TREE_ONLY


_TIMEOUT_WITHOUT_A_STOP = """
async def f(proc):
    try:
        await asyncio.wait_for(proc.{wait}(), timeout=5)
    except asyncio.TimeoutError:
        return None
"""


def test_a_timeout_that_does_not_stop_the_child_is_caught():
    """Control: the shape of the 54 sites is found for both waits, and stopping the child clears it."""
    for wait in _WAITS:
        source = _TIMEOUT_WITHOUT_A_STOP.format(wait=wait)
        line = f"await asyncio.wait_for(proc.{wait}(), timeout=5)"
        assert timed_waits(source) == [("f", line, False)]
        stopped = source.replace("return None", "await kill_and_reap(proc)")
        assert timed_waits(stopped) == [("f", line, True)]
        assert timed_waits(stopped.replace("asyncio.TimeoutError", "ValueError")) == [("f", line, False)]
        helper = "async def stop(p):\n    await kill_and_reap(p)\n"
        assert timed_waits(source.replace("return None", "await stop(proc)") + helper) == [("f", line, True)]
        assert text_count(source) == 1


def test_other_deadline_forms_are_caught_and_an_unbounded_wait_is_not():
    block = "async def f(p):\n    async with asyncio.timeout(5):\n        await p.wait()\n"
    assert timed_waits(block) == [("f", "await p.wait()", False)]
    assert timed_waits("async def f(p):\n    return await wait_for(p.wait(), 5)\n")[0][2] is False
    body = "    try:\n        await wait_for(p.wait(), 5)\n    finally:\n        pass\n    await kill_and_reap(p)\n"
    after = "async def f(p):\n" + body
    assert timed_waits(after)[0][2] is False, "a stop outside the handler does not run when the timeout propagates"
    for fine in ("await p.wait()", "await communicate_or_kill(p, timeout=5)"):
        assert timed_waits(f"async def f(p):\n    {fine}\n") == []


def test_only_a_handler_that_runs_on_the_timeout_counts():
    stop = "await kill_and_reap(p)"
    inside = "async def f(p):\n  async with timeout(5):\n    try:\n      await p.wait()\n    except {}:\n"
    for kind, stopped in (("TimeoutError", False), ("Exception", False), ("asyncio.CancelledError", True)):
        assert timed_waits(inside.format(kind) + f"      {stop}\n")[0][2] is stopped, kind
    outside = "async def f(p):\n    try:\n        async with timeout(5):\n            await p.wait()\n"
    assert timed_waits(outside + f"    except TimeoutError:\n        {stop}\n")[0][2] is True
    waited = "async def f(p):\n    try:\n        await wait_for(p.wait(), 5)\n    except TimeoutError:\n        {}\n"
    later = f"    except Exception:\n        {stop}\n"
    assert timed_waits(waited.format("return None") + later)[0][2] is False, "the first handler takes the timeout"
    twins = f"class A:\n  async def stop(self, p):\n    pass\nclass B:\n  async def stop(self, p):\n    {stop}\n"
    assert timed_waits(waited.format("await self.stop(p)") + twins)[0][2] is False, "one of the two does not stop it"


def test_an_outer_handler_counts_only_when_the_timeout_reaches_it():
    stop = "await kill_and_reap(p)"
    nested = (
        "async def f(p):\n  try:\n    try:\n      await wait_for(p.wait(), 5)\n"
        "    except TimeoutError as e:\n      {}\n  {}:\n    " + stop + "\n"
    )
    for inner, outer, stopped in (
        ("return None", "except Exception", False),
        ("return None", "except", False),
        ("return None", "finally", True),
        ("raise", "except TimeoutError", True),
        ("raise e", "except TimeoutError", True),
        ("raise ValueError from e", "except TimeoutError", False),
        ("raise ValueError from e", "except Exception", True),
    ):
        assert timed_waits(nested.format(inner, outer))[0][2] is stopped, (inner, outer)


def test_the_text_derivation_ignores_prose_and_spans_lines():
    assert text_count('"""wait_for(p.wait(), 5)"""\n# wait_for(p.wait(), 5)\n') == 0
    assert text_count("await asyncio.wait_for(\n    p.communicate(input=b''),  # note\n    timeout=5,\n)\n") == 1
    assert text_count("def f(p):\n    return wait_for(shield(p.wait()), 5)\n") == 1


def test_the_scan_reports_a_planted_site(tmp_path):
    (tmp_path / "planted.py").write_text(_TIMEOUT_WITHOUT_A_STOP.format(wait="wait"), encoding="utf-8")
    unstopped, disagree = _scan(tmp_path, ["planted.py"])
    assert unstopped == {("planted.py", "f", "await asyncio.wait_for(proc.wait(), timeout=5)"): 1}
    assert not disagree
