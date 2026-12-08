# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One declaration of the SLM locale generator's inputs, one build entry point (#22744).

Every sync (self-sync, ansible, sync-frontend.sh, bootstrap-slm.sh) delivers the paths in
``autobot-slm-frontend/scripts/locale-inputs.txt`` and the build's entry point
``autobot-slm-frontend/scripts/gen-locales.sh`` verifies them; none keeps its own copy of the list or its own
interpreter plumbing.
"""

from __future__ import annotations

import ast
import json

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_lines

_ROOT = repo_root()
_DECLARATION = "autobot-slm-frontend/scripts/locale-inputs.txt"
#: Each reads the declaration instead of naming a path.
_READERS = (
    "autobot-slm-frontend/scripts/gen-locales.sh",
    "autobot-slm-backend/services/slm_locale_inputs.py",
    "autobot-slm-backend/ansible/roles/_shared/tasks/slm_locales.yml",
    "scripts/lib/slm_locale_inputs.sh",
)
#: Where a copy of the list or of the interpreter choice must not reappear.
_NO_COPIES = (
    *_READERS[1:],
    "sync-frontend.sh",
    "autobot-infrastructure/autobot-slm-backend/scripts/bootstrap-slm.sh",
    "autobot-slm-backend/ansible/roles/_shared/tasks/build_publish_slm_frontend.yml",
    "autobot-slm-backend/services/slm_frontend_build.py",
    "autobot-slm-backend/services/role_registry.py",
)


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _declared() -> list[str]:
    lines = (cl.text.strip() for cl in code_lines(_text(_DECLARATION), name=_DECLARATION))
    return [ln for ln in lines if ln]


def test_every_declared_input_exists_in_the_repo() -> None:
    assert _declared(), "the declaration is empty"
    missing = [rel for rel in _declared() if not (_ROOT / rel).exists()]
    assert not missing, f"declared but not in the repo: {missing}"


def _code_text(rel: str, text: str) -> str:
    """*text* without comments and docstrings, so a mention in prose never counts as reading the declaration."""
    if rel.endswith(".py"):
        tree = parse_cache.parse(text)
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
        }
        return "\n".join(
            [str(n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and id(n) not in docstrings]
            + [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
            + [n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            + [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
        )
    return "\n".join(cl.text for cl in code_lines(text, name=rel))


def _reads_declaration(rel: str, text: str) -> bool:
    """True when the executable part of *text* names the declaration file AND calls a reader of it."""
    code = _code_text(rel, text)
    reader = "read_slm_locale_inputs" if rel.endswith(".py") else "locale_inputs_list"
    return "locale-inputs.txt" in code and reader in code


def _copies(text: str, declared: list[str]) -> list[str]:
    """The declared paths *text* spells out itself (a private copy of the list) plus a private interpreter choice."""
    found = [path for path in declared if path in text]
    return found + (["AUTOBOT_PYTHON"] if "AUTOBOT_PYTHON" in text else [])


def test_every_reader_reads_the_declaration_in_code_not_in_a_comment() -> None:
    unread = [rel for rel in _READERS if not _reads_declaration(rel, _text(rel))]
    assert not unread, f"does not read {_DECLARATION} in code: {unread}"


def test_a_reader_that_only_mentions_the_declaration_in_a_comment_is_not_a_reader() -> None:
    shell = "# reads scripts/locale-inputs.txt via locale_inputs_list\necho hi\n"
    yaml = "# locale-inputs.txt, locale_inputs_list\n- name: x\n"
    python = '"""Reads locale-inputs.txt with read_slm_locale_inputs."""\n# locale-inputs.txt\nx = 1\n'

    assert not _reads_declaration("a.sh", shell)
    assert not _reads_declaration("a.yml", yaml)
    assert not _reads_declaration("a.py", python)


def test_a_reader_that_calls_the_shared_reader_on_the_declaration_passes() -> None:
    shell = '. "$pkg/scripts/locale-inputs-lib.sh"\ninputs="$(locale_inputs_list "$pkg/scripts/locale-inputs.txt")"\n'
    python = '_D = ("scripts", "locale-inputs.txt")\ndef f():\n    return read_slm_locale_inputs()\n'

    assert _reads_declaration("a.sh", shell)
    assert _reads_declaration("a.py", python)


def test_no_sync_keeps_its_own_copy_of_the_list_or_the_interpreter() -> None:
    offenders = []
    for rel in _NO_COPIES:
        offenders += [f"{rel}: {hit}" for hit in _copies(_text(rel), _declared())]
    assert not offenders, f"the list / interpreter belongs to the entry point only: {offenders}"


def test_a_consumer_with_its_own_hard_coded_list_is_caught() -> None:
    declared = _declared()
    own_list = "for rel in " + " ".join(declared) + "; do rsync $rel; done\n"

    assert set(declared) <= set(_copies(own_list, declared))
    assert _copies("AUTOBOT_PYTHON=python3\n", declared) == ["AUTOBOT_PYTHON"]
    assert _copies('list="$(locale_inputs_list "$decl")"\n', declared) == []


def test_the_entry_point_is_the_prebuild_hook_of_build_slm() -> None:
    scripts = json.loads(_text("autobot-slm-frontend/package.json"))["scripts"]

    assert scripts["prebuild:slm"] == "npm run gen:locales"
    assert scripts["gen:locales"] == "sh scripts/gen-locales.sh"
    for hook in ("pretype-check", "precheck:locales"):
        assert scripts[hook] == "npm run gen:locales", f"{hook} reads the generated locales"
