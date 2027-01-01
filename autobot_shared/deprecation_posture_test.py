# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Pins the deprecation classes fixed in #22933: each check fails if the deprecated usage returns.

Interpreter-level checks run in a fresh ``python -W error::DeprecationWarning`` so a registration or
import made earlier in the test session cannot hide the warning.
"""

import ast
import configparser
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OUR_PACKAGES = ("autobot-backend", "autobot_shared", "autobot-slm-backend")
_STRICT = [sys.executable, "-W", "error::DeprecationWarning"]
_BIND_DATETIME = (
    "import sqlite3, datetime\n"
    "c = sqlite3.connect(':memory:')\n"
    "c.execute('CREATE TABLE t (ts TEXT)')\n"
    "c.execute('INSERT INTO t VALUES (?)', (datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),))\n"
)


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(_STRICT + ["-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)


def _our_sources():
    for package in OUR_PACKAGES:
        for path in (ROOT / package).rglob("*.py"):
            if "node_modules" not in path.parts and path != Path(__file__).resolve():
                yield path


def test_sqlite_default_datetime_adapter_is_deprecated_without_registration():
    """The control: the implicit adapter warns, so the registration test below measures something."""
    result = _run(_BIND_DATETIME)
    assert result.returncode != 0 and "default datetime adapter" in result.stderr


def test_registered_adapters_bind_datetime_without_warning():
    code = "from autobot_shared.sqlite_adapters import register_datetime_adapters\nregister_datetime_adapters()\n"
    result = _run(code + _BIND_DATETIME)
    assert result.returncode == 0, result.stderr


def test_registered_adapter_keeps_the_stored_text_format():
    from datetime import datetime, timezone

    from autobot_shared.sqlite_adapters import adapt_datetime

    assert adapt_datetime(datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)) == "2020-01-02 03:04:05+00:00"


def test_no_module_uses_the_removed_422_constant():
    needle = "HTTP_422_UNPROCESSABLE_" + "ENTITY"
    offenders = [str(p.relative_to(ROOT)) for p in _our_sources() if needle in p.read_text(encoding="utf-8")]
    assert not offenders, offenders


def test_shared_refusal_table_imports_without_a_deprecation_warning():
    result = _run("import autobot_shared.http_refusal")
    assert result.returncode == 0, result.stderr


def _imports_dsa(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "dsa" for a in node.names):
            return True
        if isinstance(node, ast.Import) and any(a.name.split(".")[-1] == "dsa" for a in node.names):
            return True
    return False


def test_no_autobot_code_imports_or_generates_dsa_keys():
    offenders = []
    for path in _our_sources():
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        if _imports_dsa(tree) or "ssh-dss" in source and "generate_private_key" in source:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders


def _pytest_ini() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ROOT / "pytest.ini", encoding="utf-8")
    return parser


def test_pytest_fixture_loop_scope_is_set_explicitly():
    assert _pytest_ini()["pytest"]["asyncio_default_fixture_loop_scope"] == "function"


def test_every_warning_filter_is_scoped_to_a_third_party_module():
    filters = _pytest_ini()["pytest"].get("filterwarnings", "").split("\n")
    for line in (f.strip() for f in filters if f.strip()):
        action, _message, _category, module, _lineno = (line.split(":") + [""] * 5)[:5]
        assert action == "ignore" and module, f"unscoped warning filter: {line}"
        assert module.split(".")[0] not in {"autobot_shared", "autobot_backend", "api", "services"}, line


@pytest.mark.parametrize("manifest", ["autobot-slm-backend/requirements.txt", "autobot-backend/requirements.txt"])
def test_httpx2_is_declared_for_the_supported_httpx_integration(manifest):
    assert "httpx2" in (ROOT / manifest).read_text(encoding="utf-8").split()
    assert "httpx2>=" in (ROOT / "constraints/shared.txt").read_text(encoding="utf-8")


_PATHS_FOR_ASYNCIO_CHECK = OUR_PACKAGES + ("repo_tests", "autobot-infrastructure")


def _sources_under(packages):
    for package in packages:
        for path in (ROOT / package).rglob("*.py"):
            if "node_modules" not in path.parts and path != Path(__file__).resolve():
                yield path


def _files_using_asyncio_iscoroutinefunction(paths):
    needle = "asyncio.is" + "coroutinefunction"
    return [p for p in paths if needle in p.read_text(encoding="utf-8")]


def test_the_asyncio_check_reports_the_deprecated_call_and_accepts_inspects(tmp_path):
    """The contrast row (#19439): without it, a check that finds nothing would pass as well."""
    deprecated, current = tmp_path / "deprecated.py", tmp_path / "current.py"
    deprecated.write_text("import asyncio\nasyncio.is" + "coroutinefunction(print)\n", encoding="utf-8")
    current.write_text("import inspect\ninspect.iscoroutinefunction(print)\n", encoding="utf-8")

    assert _files_using_asyncio_iscoroutinefunction([deprecated, current]) == [deprecated]


def test_no_module_calls_the_deprecated_asyncio_iscoroutinefunction():
    found = _files_using_asyncio_iscoroutinefunction(_sources_under(_PATHS_FOR_ASYNCIO_CHECK))
    offenders = [str(p.relative_to(ROOT)) for p in found]
    assert not offenders, offenders


_REMOVED_FIELD_KWARGS = re.compile(r"^\s*(?:\w+: .*Field\(.*)?\b(?:min_items|max_items|json_encoders)=", re.MULTILINE)


def test_no_pydantic_field_uses_the_removed_item_bounds_or_json_encoders():
    offenders = [
        str(p.relative_to(ROOT)) for p in _our_sources() if _REMOVED_FIELD_KWARGS.search(p.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders


def _nested_config_classes(tree: ast.AST):
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        for node in cls.body:
            if isinstance(node, ast.ClassDef) and node.name == "Config":
                yield cls.name


def test_no_pydantic_model_uses_a_class_based_config():
    offenders = []
    for path in _our_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        offenders.extend(f"{path.relative_to(ROOT)}:{name}" for name in _nested_config_classes(tree))
    assert not offenders, offenders


def test_pipeline_models_import_and_dump_json_without_a_deprecation_warning():
    code = (
        "import sys; sys.path[:0] = ['autobot-backend']\n"
        "from datetime import datetime, timezone\n"
        "from uuid import uuid4\n"
        "from knowledge.pipeline.models.chunk import ProcessedChunk\n"
        "c = ProcessedChunk(content='x', document_id=uuid4(), chunk_index=0, created_at=datetime(2020, 1, 2, tzinfo=timezone.utc))\n"
        "assert c.model_dump(mode='json')['created_at'] == '2020-01-02T00:00:00+00:00'\n"
        "assert '2020-01-02T00:00:00+00:00' in c.model_dump_json()\n"
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr
