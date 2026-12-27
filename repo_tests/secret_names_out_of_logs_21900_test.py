# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A secret's name or a raw exception never reaches a log, an HTTP detail or an error list (#21900).

**What is read.** Every tracked non-test ``.py`` file of the two backends and ``autobot_shared`` whose file name
says secret, credential or vault (Alembic versions excepted). In each, three sinks: the arguments of a log call, an
``HTTPException`` detail, and what is appended to an ``errors`` list.

**What is refused.** An identifier, attribute or string subscript that holds a secret's name (``name``, ``data.key``,
``row["name"]``, a key file's path), and an ``except ... as NAME`` exception passed whole. A redactor does not make a
name safe (it masks values), so a wrapped name is still refused; ``type(exc).__name__``, ``describe_failure(exc)``
and ``safe_log_text(exc)`` are the accepted forms of an exception. ``exc_info`` and ``logger.exception`` print the
exception text, so they are refused too.

**The boundary, declared.** Not seen: a file whose name says none of the three words (``trigger_service.py``); a name
held under another identifier; an attribute of an exception (``refusal.reason``) or a value a helper computed from
one; the text of a raised exception; a response built without ``HTTPException``; the ``names`` a helper is handed.
There is no baseline: a site is fixed, or listed in ``ALLOWED`` with the reason its text is not a stored secret's name.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterator

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_FILE = re.compile(r"secret|credential|vault", re.IGNORECASE)
_LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})
_NAME_HOLDERS = frozenset({"name", "names", "key", "secret_name", "key_name", "key_path", "secret_key_name"})
#: Calls a value passes through unchanged as far as a NAME is concerned; an exception stops at the redactors.
_TEXT_CALLS = frozenset({"str", "repr", "join", "format", "list", "sorted"})
_REDACTORS = frozenset({"safe_log_text", "sanitize_log_value", "redact_text", "redact_content"})

_SLM_ROUTES = "autobot-slm-backend/api/secrets.py"
_PROPOSALS = "autobot-backend/api/internal_slm_credential_proposals.py"
_MASKING = "autobot-backend/middleware/builtin/secret_masking.py"
#: ``(file, expression)`` -> why the text is not a stored secret's name or an exception that can carry one.
ALLOWED: dict[tuple[str, str], str] = {
    (_SLM_ROUTES, "names"): "the one refusal log: the caller gets a fixed text, the operator needs the key (#21734)",
    (_PROPOSALS, "action.name"): "an approval action's name, from the fixed table in slm_credential_actions",
    (_PROPOSALS, "refusal"): "ClaimRefused and OutcomeRefused carry fixed texts only (slm_credential_claim)",
    (_MASKING, "name"): "a masking pattern's name, never a stored secret's",
    ("autobot-slm-backend/scripts/encrypt_sso_secrets.py", "exc"): "an ImportError: it names a Python module",
    ("autobot-slm-backend/services/tls_credentials.py", "e"): "a certificate parse error; certificates are public",
    ("autobot_shared/credential_gated_registry.py", "name"): "a provider's name in the registry",
    ("autobot_shared/plugin_sdk/credential_binding.py", "name"): "a plugin's name",
}


def _population(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [
        p
        for p in paths
        if p.endswith(".py")
        and _FILE.search(p.rsplit("/", 1)[-1])
        and not is_test_filename(p, include_js=False)
        and "/tests/" not in p
        and "/migrations/versions/" not in p
    ]


REACH = declare(
    "secret-names-out-of-logs-scan",
    discover=_population,
    floor=120,  # 132 files on this branch; new in this PR, so no base declaration to compute it from yet (#23582)
    growth=40,
    what="non-test secrets, credential and vault python files",
    roots=_ROOTS,
)


def _call_name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _holds_a_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _NAME_HOLDERS
    if isinstance(node, ast.Attribute):
        return node.attr in _NAME_HOLDERS
    return isinstance(node, ast.Subscript) and getattr(node.slice, "value", None) in _NAME_HOLDERS


def _leaks(node: ast.AST, caught: frozenset[str], redacted: bool = False) -> Iterator[ast.AST]:
    """The sub-expressions of *node* that put a secret's name or a whole caught exception into its text."""
    if _holds_a_name(node) or (not redacted and isinstance(node, ast.Name) and node.id in caught):
        yield node
    elif isinstance(node, ast.Call):
        called = _call_name(node)
        if called in _TEXT_CALLS | _REDACTORS:
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                yield from _leaks(arg, caught, redacted or called in _REDACTORS)
    elif not isinstance(node, (ast.Attribute, ast.Subscript, ast.Compare)):
        for child in ast.iter_child_nodes(node):
            yield from _leaks(child, caught, redacted)


def _sink_texts(call: ast.Call) -> list[ast.AST]:
    """What *call* writes to a log, an HTTP detail or an ``errors`` list; empty when it is none of the three."""
    owner = ast.unparse(call.func.value).lower() if isinstance(call.func, ast.Attribute) else ""
    called = _call_name(call)
    if called in _LOG_METHODS and "log" in owner:
        return list(call.args)
    if called == "HTTPException":
        return [*call.args[1:2], *(k.value for k in call.keywords if k.arg == "detail")]
    return list(call.args) if called == "append" and "errors" in owner else []


def _prints_the_exception(call: ast.Call) -> bool:
    if _call_name(call) not in _LOG_METHODS or not _sink_texts(call):
        return False
    exc_info = [k.value for k in call.keywords if k.arg == "exc_info"]
    return _call_name(call) == "exception" or any(getattr(v, "value", True) for v in exc_info)


def _calls(node: ast.AST, caught: frozenset[str]) -> Iterator[tuple[ast.Call, frozenset[str]]]:
    """Every call under *node* with the exception names bound where it stands."""
    if isinstance(node, ast.ExceptHandler) and node.name:
        caught = caught | {node.name}
    if isinstance(node, ast.Call):
        yield node, caught
    for child in ast.iter_child_nodes(node):
        yield from _calls(child, caught)


def find(source: str) -> list[tuple[int, str]]:
    """``(line, expression)`` of each leak in *source*."""
    found = []
    for call, caught in _calls(ast.parse(source), frozenset()):
        found += [(call.lineno, ast.unparse(leak)) for text in _sink_texts(call) for leak in _leaks(text, caught)]
        if _prints_the_exception(call):
            found.append((call.lineno, "exc_info"))
    return found


def _measure(root: Path) -> list[tuple[str, int, str]]:
    return [
        (rel, line, leak)
        for rel in _population(root)
        for line, leak in find((root / rel).read_text(encoding="utf-8", errors="replace"))
    ]


def test_no_secret_name_or_raw_exception_reaches_a_log_a_detail_or_an_error_list() -> None:
    REACH.examined(repo_root())
    bad = [f"{rel}:{line}: {leak}" for rel, line, leak in _measure(repo_root()) if (rel, leak) not in ALLOWED]
    assert not bad, (
        "a secret's name or a raw exception reaches a log, an HTTP detail or an error list (#21900). Leave the name "
        "out, log type(exc).__name__, and answer with autobot_shared.http_refusal.fixed_refusal:\n" + "\n".join(bad)
    )


def test_every_allowed_site_still_exists() -> None:
    live = {(rel, leak) for rel, _line, leak in _measure(repo_root())}
    assert not set(ALLOWED) - live, f"delete these entries, the site is gone: {sorted(set(ALLOWED) - live)}"


def test_the_detector_sees_each_shape_it_refuses() -> None:
    raised = "def h(name, data, row):\n    try:\n        run()\n    except ValueError as exc:\n        {}\n"
    for line, leak in (
        ('logger.error("failed %s", name)', "name"),
        ('logger.info(f"stored {data.key}")', "data.key"),
        ('logger.info("prepared \'%s\'", row["name"])', "row['name']"),
        ('logger.info("stored %s", safe_log_text(", ".join(names)))', "names"),
        ('logger.error("failed: %s", exc)', "exc"),
        ('logger.error("failed: %s", str(exc))', "exc"),
        ('logger.exception("failed")', "exc_info"),
        ('logger.error("failed", exc_info=True)', "exc_info"),
        ("raise HTTPException(status_code=404, detail=f\"Secret '{name}' not found\")", "name"),
        ("raise HTTPException(409, str(exc))", "exc"),
        ('result["errors"].append(f"no key {row[\'name\']}")', "row['name']"),
    ):
        assert [found for _line, found in find(raised.format(line))] == [leak], line


def test_the_detector_passes_the_accepted_forms() -> None:
    raised = "def h(name):\n    try:\n        run()\n    except ValueError as exc:\n        {}\n"
    for line in (
        'logger.error("failed: %s", type(exc).__name__)',
        'logger.error("failed: %s", describe_failure(exc))',
        'logger.error("failed: %s", safe_log_text(exc))',
        'logger.info("deleted (ref: %s)", secret_log_ref(name))',
        'logger.error("failed", exc_info=False)',
        "raise fixed_refusal(404)",
        "raise KeyError(name)",
        "names.append(name)",
    ):
        assert find(raised.format(line)) == [], line
