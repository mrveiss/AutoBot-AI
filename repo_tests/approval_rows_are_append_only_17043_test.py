# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Approval rows are never deleted or rewritten outside the one approval service (#17043, #17038).

An approval row, its comments and the frozen ``llc_approvals`` rows are the paper trail of who
allowed what. Judged by MODEL, not by file or verb, over all non-test backend code except
migrations:

* no ``session.delete`` / ``session.merge`` of a protected row, no collection removal from one;
* no bulk ``delete()`` / ``update()`` (also ``Model.__table__``, ``query(Model)``, upsert) on a
  protected model (nor ``bulk_update_mappings``), except ``update()`` in the transition module;
* no raw SQL ``DELETE`` / ``UPDATE`` / ``TRUNCATE`` naming a protected table;
* no attribute write (also ``setattr``, ``flag_modified``) on a protected row outside the transition
  module, except as often as :data:`RECORDED_WRITES` records for that function.

``TaskApprovalLink`` is not protected: unlinking a task deletes the link, not the approval.
A ``delete``, bulk statement or interpolated SQL whose target cannot be resolved is reported, not
passed (:data:`REVIEWED_UNRESOLVED`). Attribute writes are NOT covered by that promise; see below.

WHAT THIS CANNOT SEE
--------------------
* An attribute write on a row held in a variable that neither resolves to a protected model in
  its own scope nor has "approval" in its name (a row returned by a helper and called ``row``).
* A ``session.delete`` of such a row in a module that never names a protected model, when the
  variable's name does not say "approval".
* ``m.__table__.delete()`` with *m* chosen at run time: no ``query`` or ``insert`` names a target.
* A session reached through a receiver not named ``*session*``, ``db``, ``sess`` or ``s``.
* ``bulk_save_objects``, a statement built by reflection (``getattr``) or on a table object held in a
  variable other than through ``update()`` / ``delete()``, SQL whose verb is assembled from parts,
  and database-side effects (cascades, triggers, hand-run SQL).
* Code outside ``autobot-backend`` and ``autobot_shared``.
"""

from __future__ import annotations

import ast
import functools
import re
from collections import Counter
from pathlib import Path
from typing import Callable

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.ast_own_scope import SCOPE_NODES, owned_nodes
from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot_shared")
TRANSITION_MODULE = "autobot-backend/services/approval_lifecycle.py"
PROTECTED = frozenset({"Approval", "ApprovalComment", "LLCApproval"})
_COLUMNS = frozenset(
    "approval_id approval_type author author_type body company_id context created_at decided_at "
    "decided_by_agent_id decided_by_user description expires_at id owner_user payload payload_hash "
    "requested_by_agent updated_at "
    "requested_by_agent_id resume_ref risk_tier source status title type workflow_id workflow_step".split()
)

#: Attribute writes that exist today, ``(module, function, column): how many``. Each changes a row's content, not
#: who decided it: a pending proposal's preview or plan being refreshed, and the outcome of an executed cleanup
#: written back to its approval. Whether they may stay is an owner decision; the counts only go down.
RECORDED_WRITES = {
    ("autobot-backend/llc/scheduler/workspace_lease_sweep.py", "_execute_approved", "context"): 1,
    ("autobot-backend/services/kb_wipe_action.py", "refresh_pending_plan", "context"): 1,
    ("autobot-backend/services/project_backfill_proposal.py", "propose_project_backfill", "context"): 1,
    ("autobot-backend/services/project_backfill_proposal.py", "propose_project_backfill", "description"): 1,
}

_EXECUTOR = "autobot-backend/services/workflow_automation/executor.py"

#: Sites the name "approval" catches that are not an approval row, or not a column of one.
NOT_APPROVAL_ROWS = {
    # an in-memory workflow plan, never stored in an approval table
    (_EXECUTOR, "present_plan_for_approval", "status"): 1,
    (_EXECUTOR, "wait_for_plan_approval", "status"): 1,
    (_EXECUTOR, "handle_plan_approval_response", "status"): 3,
    # a private attribute that is never persisted (the verified decider)
    ("autobot-backend/services/approval_execution.py", "set_verified_decider", "setattr"): 1,
    # an unmapped attribute, never stored (the handler's word that its action did not complete)
    ("autobot-backend/services/approval_execution.py", "note_not_done", "setattr"): 1,
}

#: Targets whose model is chosen at run time, read and found not to reach an approval table.
REVIEWED_UNRESOLVED = frozenset(
    {
        ("autobot-backend/llc/services/company_os/graphs.py", "delete(model)"),
        ("autobot-backend/utils/async_database_pool.py", "UPDATE {?}"),
        # the user table of whichever service calls it
        ("autobot_shared/user_management/legacy_email_scan.py", "update(user_model)"),
    }
)

_SCHEMA = r"(?:\"?\w+\"?\.)?"  # quoted or not
_TABLE = rf"(?:only\s+)?{_SCHEMA}\"?(?:approvals|approval_comments|llc_approvals)\b\"?"
#: The targets a ``TRUNCATE`` lists before the one that matched.
_EARLIER = rf"(?:(?:only\s+)?{_SCHEMA}(?:\"?\w+\"?|\{{\?\}})\s*\*?\s*,\s*)*"
_SQL_WRITE = re.compile(
    rf"\bdelete\s+from\s+{_TABLE}|\btruncate\s+(?:table\s+)?{_EARLIER}{_TABLE}"
    rf"|\bupdate\s+{_TABLE}(?:\s+(?:as\s+)?\w+)?\s+set\b",
    re.IGNORECASE,
)
_SQL_UNRESOLVED = re.compile(
    rf"\b(DELETE\s+FROM|TRUNCATE\s+TABLE|UPDATE(?=\s+\{{\?\}}\s+SET\b))\s+(?:{_EARLIER}\{{\?\}}|$)",
    re.IGNORECASE,
)
_PASSTHROUGH = frozenset(
    "all execution_options filter filter_by first join limit offset one one_or_none options order_by "
    "scalar_one scalar_one_or_none scalars unique where with_for_update".split()
)
_SESSION_NAMES = frozenset({"db", "sess", "s"})


def _dotted_tail(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _class_of(node: ast.AST, aliases: dict[str, str]) -> str | None:
    """The mapped class an expression names (``Approval``, ``Approval.id``, ``m.Approval.__table__``)."""
    while isinstance(node, ast.Attribute):
        if node.attr[:1].isupper():
            return aliases.get(node.attr, node.attr)
        node = node.value
    name = aliases.get(getattr(node, "id", ""), getattr(node, "id", ""))
    return name if name[:1].isupper() else None


def _resolve(node: ast.AST | None, env: dict, aliases: dict[str, str]) -> set[str]:
    """The models a value may hold; empty means unknown."""
    if isinstance(node, ast.Await):
        return _resolve(node.value, env, aliases)
    if isinstance(node, ast.Name):
        return env.get(node.id, set())
    if isinstance(node, ast.Attribute):
        return {"approval": {"Approval"}, "comments": {"ApprovalComment"}}.get(node.attr, set())
    if not isinstance(node, ast.Call):
        return set()
    tail, first = _dotted_tail(node.func), node.args[0] if node.args else None
    if tail in {"select", "query"}:
        return {name for name in (_class_of(arg, aliases) for arg in node.args) if name}
    if tail in {"get", "get_one", "scalar", "execute", "scalars", "list", "sorted", "reversed"} and first:
        named = _class_of(first, aliases) if tail in {"get", "get_one"} else None
        return {named} if named else _resolve(first, env, aliases)
    if tail in _PASSTHROUGH and isinstance(node.func, ast.Attribute):
        return _resolve(node.func.value, env, aliases)
    constructed = aliases.get(tail, tail)
    return {constructed} if constructed[:1].isupper() else set()


def _annotated(annotation: ast.AST | None, aliases: dict[str, str]) -> set[str]:
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        words = re.findall(r"\w+", annotation.value)
    else:
        words = [_dotted_tail(n) for n in ast.walk(annotation)] if annotation else []
    return {aliases.get(w, w) for w in words} & PROTECTED


def _bindings(node: ast.AST) -> list[tuple[ast.AST, ast.AST]]:
    """``(target, value)`` pairs a node binds."""
    if isinstance(node, ast.Assign):
        return [(target, node.value) for target in node.targets]
    if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        return [(node.target, node.value)]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return [(node.target, node.iter)]
    return []


def _environment(nodes: list[ast.AST], outer: dict, aliases: dict[str, str]) -> dict:
    env = dict(outer)
    for node in nodes:
        if isinstance(node, ast.arg):
            env[node.arg] = _annotated(node.annotation, aliases)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if declared := _annotated(node.annotation, aliases):
                env[node.target.id] = env.get(node.target.id, set()) | declared
    for _ in range(4):  # a chain statement -> result -> row -> loop variable
        for node in nodes:
            for target, value in _bindings(node):
                found = _resolve(value, env, aliases)
                if isinstance(target, ast.Name) and found:
                    env[target.id] = env.get(target.id, set()) | found
    return env


def _is_session(node: ast.AST) -> bool:
    tail = _dotted_tail(node).lower()
    return "session" in tail or tail in _SESSION_NAMES


def _chain_targets(node: ast.AST, names: set[str], aliases: dict[str, str]) -> list[ast.AST]:
    """What each call to one of *names* takes first, anywhere down a method chain."""
    found: list[ast.AST] = []
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            verb = _dotted_tail(node.func)
            if aliases.get(verb, verb) in names and node.args:
                found.append(node.args[0])
            node = node.func
        else:
            node = node.value
    return found


def _flattened(targets: list[ast.AST]) -> list[ast.AST]:
    """Assignment targets with tuple, list and starred forms opened up."""
    found: list[ast.AST] = []
    for target in targets:
        if isinstance(target, (ast.Tuple, ast.List)):
            found += _flattened(target.elts)
        else:
            found.append(target.value if isinstance(target, ast.Starred) else target)
    return found


def _label(verb: str, target: ast.AST) -> str:
    return f"{verb}({ast.unparse(target)})"


class _Module:
    """One module's findings, ``(kind, function, detail)``."""

    def __init__(self, rel: str, tree: ast.Module) -> None:
        self.rel, self.found = rel, []
        imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        self.aliases = {a.asname: a.name for n in imports for a in n.names if a.asname}
        self.sql_verbs = {
            a.asname or a.name
            for n in imports
            if (n.module or "").startswith("sqlalchemy")
            for a in n.names
            if a.name in {"update", "delete"}
        }
        self.touches = any(a.name in PROTECTED for n in imports for a in n.names)
        self._scope(tree, "<module>", dict)

    def _scope(self, scope: ast.AST, name: str, outer: Callable[[], dict]) -> None:
        nodes = list(owned_nodes(scope, enter=(ast.Lambda,)))
        # built on first use: almost no scope reaches anything that needs a model resolved
        env = functools.lru_cache(maxsize=1)(lambda: _environment(nodes, outer(), self.aliases))
        docstring = scope.body[0].value if ast.get_docstring(scope) is not None else None
        for node in nodes:
            if isinstance(node, SCOPE_NODES) and not isinstance(node, ast.Lambda):
                self._scope(node, node.name, env)
            elif isinstance(node, ast.Call):
                self._call(node, name, env)
            elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                self._write(node, name, env)
            elif isinstance(node, (ast.Constant, ast.JoinedStr)) and node is not docstring:
                self._sql(node, name)

    def _add(self, kind: str, function: str, detail: str) -> None:
        self.found.append((kind, function, detail))

    def _judge(self, kind: str, function: str, models: set[str], label: str) -> None:
        if not models:
            self._add("unresolved", function, label)
        elif models & PROTECTED:
            self._add(kind, function, label)

    def _call(self, call: ast.Call, function: str, env: Callable[[], dict]) -> None:
        func, tail = call.func, _dotted_tail(call.func)
        on = func.value if isinstance(func, ast.Attribute) else None
        first = call.args[0] if call.args else None
        named = isinstance(func, ast.Name) and tail in self.sql_verbs
        namespaced = tail in {"update", "delete"} and on is not None and _dotted_tail(on) in {"sa", "sqlalchemy"}
        if (named or namespaced) and first is not None:
            model = _class_of(first, self.aliases)
            allowed = self.rel == TRANSITION_MODULE and _func_verb(func, self.aliases) == "update"
            if not (allowed and model):
                self._judge("bulk", function, {model} if model else set(), _label(tail, first))
        elif tail in {"delete", "merge"} and on is not None and _is_session(on) and len(call.args) == 1:
            if self.touches or "approval" in ast.unparse(first).lower():
                self._judge("delete", function, _resolve(first, env(), self.aliases), _label(tail, first))
        elif tail in {"delete", "update", "on_conflict_do_update"} and on is not None:
            names = {"insert"} if tail == "on_conflict_do_update" else {"query"}
            table = {_class_of(on, self.aliases)} if _dotted_tail(on) == "__table__" else set()
            targets = _chain_targets(on, names, self.aliases)
            classes = (table | {_class_of(target, self.aliases) for target in targets}) - {None}
            if classes & PROTECTED:
                self._add("bulk", function, ast.unparse(func))
            elif targets and not classes:  # a query or insert whose model is chosen at run time
                self._add("unresolved", function, ast.unparse(func))
        elif tail in {"remove", "clear", "pop"} and _dotted_tail(on) == "comments":
            if _resolve(getattr(on, "value", None), env(), self.aliases) & PROTECTED:
                self._add("delete", function, ast.unparse(func))
        elif tail == "bulk_update_mappings" and first is not None:
            model = _class_of(first, self.aliases)
            self._judge("bulk", function, {model} if model else set(), _label(tail, first))
        elif tail == "flag_modified" and first is not None:
            if self._is_row(first, env):
                self._add("write", function, tail)
        elif tail == "setattr" and len(call.args) == 3 and self._is_column(call.args[1]):
            if self._is_row(first, env):
                self._add("write", function, "setattr")

    def _is_column(self, name: ast.AST) -> bool:
        """A ``setattr`` name that is a column, or is not a literal and so may be one."""
        return not isinstance(name, ast.Constant) or name.value in _COLUMNS

    def _is_row(self, node: ast.AST, env: Callable[[], dict]) -> bool:
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return False
        models = _resolve(node, env(), self.aliases)
        return bool(models & PROTECTED) or (not models and "approval" in _dotted_tail(node).lower())

    def _write(self, node: ast.AST, function: str, env: Callable[[], dict]) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in _flattened(targets):
            if isinstance(target, ast.Attribute) and target.attr in _COLUMNS | {"comments"}:
                if self._is_row(target.value, env) and self.rel != TRANSITION_MODULE:
                    self._add("write", function, target.attr)

    def _sql(self, node: ast.AST, function: str) -> None:
        parts = node.values if isinstance(node, ast.JoinedStr) else [node]
        text = "".join(str(p.value) if isinstance(p, ast.Constant) else "{?}" for p in parts)
        if match := _SQL_WRITE.search(text):
            self._add("sql", function, " ".join(match.group(0).split()))
        elif match := _SQL_UNRESOLVED.search(text):
            self._add("unresolved", function, f"{match.group(1)} {{?}}")


def _func_verb(func: ast.AST, aliases: dict[str, str]) -> str:
    """``update`` or ``delete``, whatever the statement function was imported as."""
    tail = _dotted_tail(func)
    return aliases.get(tail, tail)


#: Every finding needs one of these words in the source, so a module without them is read but not walked.
_CANDIDATE = re.compile(r"delete|update|truncate|merge|approval|comments", re.IGNORECASE)


def findings(rel: str, source: str) -> list[tuple[str, str, str]]:
    if not _CANDIDATE.search(source):
        return []
    return _Module(rel, parse_cache.parse(source)).found


def _is_backend_source(rel: str) -> bool:
    if not rel.endswith(".py") or any(part in rel for part in ("/tests/", "/testkit/", "/migrations/")):
        return False
    return not is_test_filename(rel)


def _source_population(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if _is_backend_source(rel)]
    except EmptyEnumeration:
        return []


def _all_python(root: Path) -> int:
    try:
        return sum(1 for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: Non-test, non-migration source is a little over half of the tracked ``.py`` under the two roots.
REACH = declare(
    "approval-rows-append-only-17043",
    discover=_source_population,
    reference=_all_python,
    min_fraction=0.45,
    what="non-test python source",
    roots=_ROOTS,
)


@functools.lru_cache(maxsize=1)
def _tree_findings() -> tuple[tuple[str, str, str, str], ...]:
    """``(kind, module, function, detail)`` over the live tree; a module that will not parse fails the guard."""
    root = repo_root()
    found, read = [], 0
    for rel in REACH.examined(root):
        for kind, function, detail in findings(rel, (root / rel).read_text(encoding="utf-8")):
            found.append((kind, rel, function, detail))
        read += 1
    REACH.completed(read, root)
    return tuple(found)


def _of(*kinds: str) -> list[tuple[str, str, str, str]]:
    return [f for f in _tree_findings() if f[0] in kinds]


def test_no_code_deletes_or_rewrites_an_approval_row() -> None:
    offending = sorted(_of("delete", "bulk", "sql"))
    assert not offending, (
        f"#17043: approval rows and their history are never deleted or rewritten: {offending}. Change status "
        "through services/approval_lifecycle.py, and append an ApprovalComment for anything else."
    )


def test_attribute_writes_outside_the_transition_module_are_the_recorded_ones() -> None:
    found = Counter((rel, function, detail) for _, rel, function, detail in _of("write"))
    listed = Counter(RECORDED_WRITES | NOT_APPROVAL_ROWS)
    assert not found - listed, f"#17043: new write to an approval row: {sorted(found - listed)}"
    assert not listed - found, f"lower or remove in RECORDED_WRITES / NOT_APPROVAL_ROWS: {sorted(listed - found)}"


def test_every_unresolved_target_has_been_read() -> None:
    found = {(rel, detail) for _, rel, _, detail in _of("unresolved")}
    new, stale = found - REVIEWED_UNRESOLVED, REVIEWED_UNRESOLVED - found
    assert not new, f"#17043: cannot tell which model these reach, so they are not passed: {sorted(new)}"
    assert not stale, f"remove from REVIEWED_UNRESOLVED: {sorted(stale)}"


def test_the_scan_reads_the_modules_that_matter() -> None:
    scanned = set(REACH.examined(repo_root()))
    for rel in (TRANSITION_MODULE, "autobot-backend/services/approval_gate_service.py"):
        assert rel in scanned, f"the scan never read {rel}"


_HEAD = "from sqlalchemy import delete, select, text, update\nfrom models.approval import Approval, TaskApprovalLink\n"


def _planted(body: str, rel: str = "autobot-backend/services/x.py") -> set[str]:
    source = _HEAD + "async def f(session, approval: Approval, key):\n    " + body.replace("\n", "\n    ")
    return {kind for kind, _, _ in findings(rel, source)}


def test_planted_violations_are_found() -> None:
    assert _planted("await session.delete(approval)") == {"delete"}
    assert _planted("row = await session.get(Approval, key)\nawait session.delete(row)") == {"delete"}
    assert _planted(
        "stmt = select(Approval).where(Approval.id == key)\nres = await session.execute(stmt)\n"
        "for row in res.scalars().all():\n    await session.delete(row)"
    ) == {"delete"}
    assert _planted("await session.execute(delete(Approval))") == {"bulk"}
    assert _planted("await session.execute(update(Approval).values(status='approved'))") == {"bulk"}
    assert _planted("await session.execute(Approval.__table__.delete())") == {"bulk"}
    assert _planted("session.query(Approval).filter(Approval.id == key).delete()") == {"bulk"}
    assert _planted("await session.execute(text('DELETE FROM approvals WHERE id = :id'))") == {"sql"}
    assert _planted("await session.execute(text('update approval_comments set body = :b'))") == {"sql"}
    assert _planted("approval.status = 'approved'") == {"write"}
    assert _planted("approval.comments.clear()") == {"delete"}
    assert _planted("self.approval.status = 'approved'") == {"write"}
    assert _planted("approval.status, key = 'approved', 1") == {"write"}
    assert _planted("approval.id = key") == {"write"}
    assert _planted("approval.updated_at = key") == {"write"}
    assert _planted("flag_modified(approval, 'context')") == {"write"}
    assert _planted("run(lambda: session.delete(approval))") == {"delete"}
    assert _planted("await session.run_sync(lambda s: s.bulk_update_mappings(Approval, key))") == {"bulk"}


def test_two_writes_in_one_function_count_twice() -> None:
    source = _HEAD + "async def f(approval: Approval):\n    approval.context = 1\n    approval.context = 2\n"
    assert len(findings("autobot-backend/services/x.py", source)) == 2


def test_an_unresolved_target_is_reported_not_passed() -> None:
    assert _planted("row = await load(key)\nawait session.delete(row)") == {"unresolved"}
    assert _planted("await session.execute(delete(key))") == {"unresolved"}
    assert _planted("await session.execute(text(f'DELETE FROM {key}'))") == {"unresolved"}


def test_the_allowed_forms_pass() -> None:
    """The negative control: unlinking a task, the transition module's UPDATE, and reads."""
    unlink = (
        "stmt = select(TaskApprovalLink).where(TaskApprovalLink.approval_id == key)\n"
        "result = await session.execute(stmt)\nlink = result.scalar_one_or_none()\nawait session.delete(link)"
    )
    assert _planted(unlink) == set()
    assert _planted("await session.execute(update(Approval).values(status='x'))", TRANSITION_MODULE) == set()
    assert _planted("await session.execute(delete(Approval))", TRANSITION_MODULE) == {"bulk"}
    assert _planted("await session.execute(select(Approval).where(Approval.status == 'pending'))") == set()
    assert _planted("x = 'you may delete from approvals nowhere'") == {"sql"}
    assert _planted("# delete from approvals\nx = 'update approvals list'") == set()


def _sql_kinds(statement: str) -> set[str]:
    return _planted(f"await session.execute(text({statement!r}))")


def test_a_quoted_schema_does_not_hide_the_table() -> None:
    assert _sql_kinds('UPDATE "public"."approvals" SET status = :s') == {"sql"}
    assert _sql_kinds('UPDATE "public".approvals SET status = :s') == {"sql"}
    assert _sql_kinds('UPDATE "public"."approvals_archive" SET status = :s') == set()


def test_every_target_of_a_truncate_is_read() -> None:
    assert _sql_kinds("TRUNCATE TABLE approvals, task_approval_links CASCADE") == {"sql"}
    assert _sql_kinds('TRUNCATE TABLE task_approval_links, "public"."approvals" CASCADE') == {"sql"}
    assert _sql_kinds("TRUNCATE TABLE task_approval_links, users CASCADE") == set()
    assert _planted("await session.execute(text(f'TRUNCATE TABLE users, {key}'))") == {"unresolved"}


@pytest.mark.parametrize("verb", ["delete from", "truncate table", "update"])
def test_a_lower_case_statement_with_a_run_time_table_is_reported(verb: str) -> None:
    tail = " set a = 1" if verb == "update" else ""
    assert _planted(f"await session.execute(text(f'{verb} {{key}}{tail}'))") == {"unresolved"}
    assert _planted(f"await session.execute(text(f'{verb} users{tail}'))") == set()


def test_a_local_annotation_names_the_row() -> None:
    assert _planted("row: Approval = await load(key)\nrow.status = 'approved'") == {"write"}
    assert _planted("row: TaskApprovalLink = await load(key)\nrow.status = 'approved'") == set()


@pytest.mark.parametrize(
    "chain",
    ["session.query({}).delete()", "insert({}).on_conflict_do_update()", "session.bulk_update_mappings({}, key)"],
)
def test_a_bulk_write_to_a_run_time_model_is_reported(chain: str) -> None:
    assert _planted(chain.format("key")) == {"unresolved"}
    assert _planted(chain.format("Approval")) == {"bulk"}
    assert _planted(chain.format("TaskApprovalLink")) == set()


def test_a_dictionary_update_is_not_a_bulk_write() -> None:
    assert _planted("cache.update(key)\ncache.delete()") == set()
