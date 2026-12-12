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
    path = tmp_path / "app.ts"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def _run(tmp_path, js_file, **flags):
    tool = optimizer.ConsoleLogCleaner(str(tmp_path))
    tool._apply_cli_args(argparse.Namespace(**flags))
    tool.process_file(js_file)
    return js_file.read_text(encoding="utf-8")


def test_default_removes_every_console_log_and_keeps_other_methods(tmp_path, js_file):
    out = _run(tmp_path, js_file)
    # the env-guarded call goes WITH its guard: a leftover ``DEV &&`` would make the next statement dev-only
    assert out == "function f() {\n  console.error('kept');\n}\n"


def test_dev_mode_keeps_env_guarded_logs_and_removes_the_rest(tmp_path, js_file):
    out = _run(tmp_path, js_file, dev_mode=True)
    assert out == (
        "function f() {\n" "  import.meta.env.DEV && console.log('dev only');\n" "  console.error('kept');\n" "}\n"
    )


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


def _run_source(tmp_path, name, source, **flags):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return _run(tmp_path, path, **flags), source


@pytest.mark.parametrize(
    "name, source",
    [
        ("app.js", "console.log('x');\n"),  # import.meta is not valid in CommonJS
        ("app.cjs", "console.log('x');\n"),
        ("app.ts", "const f = (x) => console.log(x);\n"),  # arrow-expression body
        ("app.ts", "const f = (x) =>\n  console.log(x);\n"),
        ("app.ts", "const v = a ?? console.log('x');\n"),
        ("app.ts", "console.log('x') ?? y;\n"),
        ("App.vue", "<template>\n  <p @click=\"console.log('x')\">{{ console.log('y') }}</p>\n</template>\n"),
    ],
)
def test_replace_with_dev_logging_leaves_unsafe_shapes_unchanged(tmp_path, name, source):
    out, original = _run_source(tmp_path, name, source, replace_with_dev_logging=True)
    assert out == original


def test_replace_with_dev_logging_guards_statement_positions(tmp_path):
    source = "if (a) { console.log('a'); }\nfoo(); console.log('b');\n  console.log('c');\n"
    out, _ = _run_source(tmp_path, "app.mjs", source, replace_with_dev_logging=True)
    assert f"{GUARD}console.log('a')" in out and f"{GUARD}console.log('b')" in out
    assert f"  {GUARD}console.log('c')" in out


def test_replace_with_dev_logging_guards_only_the_vue_script_block(tmp_path):
    source = "<template>\n  <p>{{ console.log('t') }}</p>\n</template>\n<script setup>\nconsole.log('s');\n</script>\n"
    out, _ = _run_source(tmp_path, "App.vue", source, replace_with_dev_logging=True)
    assert f"{GUARD}console.log('s')" in out
    assert "{{ console.log('t') }}" in out


@pytest.mark.parametrize("close", ["</script >", "</SCRIPT>", "</SCRIPT\t>", '</script foo="bar">'])
def test_vue_script_block_end_tag_variants(tmp_path, close):
    source = (
        "<template>\n  <p>{{ console.log('t') }}</p>\n</template>\n<SCRIPT setup>\nconsole.log('s');\n" + close + "\n"
    )
    out, _ = _run_source(tmp_path, "App.vue", source, replace_with_dev_logging=True)
    assert f"{GUARD}console.log('s')" in out
    assert "{{ console.log('t') }}" in out


@pytest.mark.parametrize(
    "line",
    [
        "if (process.env.NODE_ENV === 'production') console.log('p');",
        "if (!import.meta.env.DEV) console.log('p');",
        "if (import.meta.env.PROD) console.log('p');",
    ],
)
def test_dev_mode_removes_prod_only_calls(tmp_path, line):
    out, _ = _run_source(tmp_path, "app.ts", line + "\n", dev_mode=True)
    assert out == ""  # the whole statement, never an unfinished ``if (...)``


def test_dev_mode_removes_a_call_behind_a_negated_dev_check(tmp_path):
    source = "!import.meta.env.DEV && console.log('production');\nconsole.error('kept');\n"
    out, _ = _run_source(tmp_path, "app.ts", source, dev_mode=True)
    assert out == "console.error('kept');\n"


def test_replace_with_dev_logging_does_not_stack_a_guard_on_a_negated_dev_check(tmp_path):
    source = "!import.meta.env.DEV && console.log('production');\n"
    out, original = _run_source(tmp_path, "app.ts", source, replace_with_dev_logging=True)
    assert out == original


def test_a_call_continued_by_a_nullish_operand_on_the_next_line_is_not_guarded(tmp_path):
    source = 'console.log("x")\n  ?? fallback();\n'
    out, original = _run_source(tmp_path, "app.mjs", source, replace_with_dev_logging=True)
    assert out == original
    out, _ = _run_source(tmp_path, "b.mjs", 'console.log("x");\n', replace_with_dev_logging=True)
    assert out == f'{GUARD}console.log("x");\n'


@pytest.mark.parametrize(
    "line",
    [
        "if (import.meta.env.DEV) console.log('d');",
        "if (process.env.NODE_ENV !== 'production') console.log('d');",
        "if (process.env.NODE_ENV === 'development') console.log('d');",
    ],
)
def test_dev_mode_keeps_positive_dev_checks(tmp_path, line):
    out, original = _run_source(tmp_path, "app.ts", line + "\n", dev_mode=True)
    assert out == original


def test_dev_mode_keeps_calls_inside_a_multiline_dev_block_only(tmp_path):
    source = "if (import.meta.env.DEV) {\n  console.log('in');\n  if (x) {\n    console.log('nested');\n  }\n}\nconsole.log('out');\n"
    out, _ = _run_source(tmp_path, "app.ts", source, dev_mode=True)
    assert "console.log('in')" in out and "console.log('nested')" in out
    assert "console.log('out')" not in out


_ELSE_SOURCE = "if (import.meta.env.DEV) {\n  console.log('d');\n} else {\n  console.log('p');\n}\n"


def test_dev_mode_removes_calls_in_the_else_of_a_dev_block(tmp_path):
    out, _ = _run_source(tmp_path, "app.ts", _ELSE_SOURCE, dev_mode=True)
    assert "console.log('d')" in out and "console.log('p')" not in out


def test_replace_with_dev_logging_guards_the_else_of_a_dev_block(tmp_path):
    out, _ = _run_source(tmp_path, "app.ts", _ELSE_SOURCE, replace_with_dev_logging=True)
    assert "  console.log('d');" in out and f"{GUARD}console.log('p')" in out


def test_dev_mode_keeps_a_dev_check_anded_with_more_terms(tmp_path):
    line = "if (import.meta.env.DEV && verbose) console.log('d');"
    out, original = _run_source(tmp_path, "app.ts", line + "\n", dev_mode=True)
    assert out == original


def test_dev_mode_removes_a_dev_check_ored_with_more_terms(tmp_path):
    out, _ = _run_source(tmp_path, "app.ts", "if (import.meta.env.DEV || verbose) console.log('p');\n", dev_mode=True)
    assert "console.log" not in out


@pytest.mark.parametrize(
    "source, expected",
    [
        ("if (a) { x(); } else if (c) console.log(x);\nnext();\n", "if (a) { x(); } else {}\nnext();\n"),
        ("if (a) { x(); } else if (c) console.log(x)\nnext();\n", "if (a) { x(); } else {}\nnext();\n"),
        ("if (a) x();\nelse if (c) console.log(y);\nnext();\n", "if (a) x();\nelse {}\nnext();\n"),
        ("if (a) x();\nelse console.log(z);\nnext();\n", "if (a) x();\nelse {}\nnext();\n"),
        ("if (a) {\n  x();\n}\nelse if (c) console.log(y);\nnext();\n", "if (a) {\n  x();\n}\nelse {}\nnext();\n"),
        ("if (a) x();\nelse\n  console.log(z);\nnext();\n", "if (a) x();\nelse\n  {}\nnext();\n"),
        ("if (a) x(); else console.log(z); next();\n", "if (a) x(); else {} next();\n"),
        # not an ``else`` body: removed as before
        ("if (a) {\n  x();\n} else {\n  console.log(p);\n}\n", "if (a) {\n  x();\n} else {\n}\n"),
        ("if (c) console.log(x);\nnext();\n", "next();\n"),
        ("const otherelse = 1; console.log(x);\n", "const otherelse = 1; \n"),
    ],
)
def test_default_never_leaves_a_dangling_else(tmp_path, source, expected):
    out, _ = _run_source(tmp_path, "app.ts", source)
    assert out == expected


def test_dev_mode_removes_a_call_behind_a_ternary_condition(tmp_path):
    src = "if (import.meta.env.DEV && verbose ? true : true) {\n  console.log('x');\n}\n"
    out, _ = _run_source(tmp_path, "app.ts", src, dev_mode=True)
    assert "console.log" not in out


def test_dev_mode_ignores_braces_inside_strings_when_tracking_a_block(tmp_path):
    src = "if (import.meta.env.DEV) {\n  const m = '{';\n  console.log('d');\n}\nconsole.log('p');\n"
    out, _ = _run_source(tmp_path, "app.ts", src, dev_mode=True)
    assert "console.log('d')" in out and "console.log('p')" not in out


def test_dev_mode_keeps_an_unbraced_next_line_dev_body_and_leaves_following_code(tmp_path):
    src = "if (import.meta.env.DEV)\n  console.log('d');\nrun();\n"
    out, original = _run_source(tmp_path, "app.ts", src, dev_mode=True)
    assert out == original


@pytest.mark.parametrize("tail", ["\n  === undefined && run();\n", " /* c */\n  ?? x;\n", " && run();\n", ", run();\n"])
def test_replace_with_dev_logging_skips_a_call_continued_by_an_operator(tmp_path, tail):
    src = "console.log('x')" + tail
    out, original = _run_source(tmp_path, "app.mjs", src, replace_with_dev_logging=True)
    assert out == original


def test_replace_with_dev_logging_still_guards_independent_statements(tmp_path):
    out, _ = _run_source(
        tmp_path, "app.mjs", "console.log('a')\nconsole.log('b');\nrun()\n", replace_with_dev_logging=True
    )
    assert out.count(GUARD) == 2
