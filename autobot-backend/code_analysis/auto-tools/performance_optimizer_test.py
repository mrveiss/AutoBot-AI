# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``--dev-mode`` and ``--replace-with-dev-logging`` do what their help says (#12678).

Assertions are on file bytes, not on a reported counter: the tool rewrites source in place.
"""

import argparse
import importlib.util
import pathlib
import sys

import pytest

_DIR = pathlib.Path(__file__).resolve().parent


def _load(name):
    sys.path.insert(0, str(_DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(_DIR))


_load("tool_base")
optimizer = _load("performance_optimizer")

GUARD = optimizer.DEV_LOG_GUARD
SOURCE = (
    "function f() {\n"
    "  console.log('plain');\n"
    "  import.meta.env.DEV && console.log('dev only');\n"
    "  console.error('kept');\n"
    "}\n"
)


@pytest.fixture
def js_file(tmp_path):
    path = tmp_path / "app.js"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def _run(tmp_path, js_file, **flags):
    tool = optimizer.ConsoleLogCleaner(str(tmp_path))
    tool._apply_cli_args(argparse.Namespace(**flags))
    tool.process_file(js_file)
    return js_file.read_text(encoding="utf-8")


def test_default_removes_every_console_log_and_keeps_other_methods(tmp_path, js_file):
    out = _run(tmp_path, js_file)
    assert "console.log" not in out
    assert "console.error('kept')" in out


def test_dev_mode_keeps_env_guarded_logs_and_removes_the_rest(tmp_path, js_file):
    out = _run(tmp_path, js_file, dev_mode=True)
    assert "console.log('plain')" not in out
    assert "import.meta.env.DEV && console.log('dev only');" in out
    assert "console.error('kept')" in out


def test_replace_with_dev_logging_guards_instead_of_deleting(tmp_path, js_file):
    out = _run(tmp_path, js_file, replace_with_dev_logging=True)
    assert f"  {GUARD}console.log('plain');" in out
    assert out.count("console.log") == 2
    assert f"{GUARD}{GUARD}" not in out and "DEV && import.meta" not in out
    assert "console.error('kept')" in out


def test_replace_with_dev_logging_is_idempotent(tmp_path, js_file):
    once = _run(tmp_path, js_file, replace_with_dev_logging=True)
    assert _run(tmp_path, js_file, replace_with_dev_logging=True) == once


def test_replace_with_dev_logging_dry_run_leaves_bytes(tmp_path, js_file):
    assert _run(tmp_path, js_file, replace_with_dev_logging=True, dry_run=True) == SOURCE
