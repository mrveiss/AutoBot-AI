# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Import bootstrap, HTML rewrite set and minified-code skip of the auto-tools scripts.

#19913: every script resolves ``utils.*`` / ``autobot_shared.*`` with no ``PYTHONPATH``.
#19914: the rewriters select only the canonical rewrite subset (no ``.xhtml`` / ``.shtml``).
#19046: the deep sanitizer skips a match only for minified/vendored code, never for a framework name.
"""

import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest

from autobot_shared.status_enums import Severity
from autobot_shared.testfile_names import is_test_filename

_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS = sorted(p.stem for p in _DIR.glob("*.py") if not p.stem.startswith("_") and not is_test_filename(p.name))


def _load(name):
    """Load a script by path under its bare name, as ``python <script>`` does."""
    sys.path.insert(0, str(_DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(_DIR))


@pytest.mark.parametrize("script", SCRIPTS)
def test_script_imports_with_empty_pythonpath_from_outside_the_repo(script, tmp_path):
    """The import step of ``python <script>.py``: script dir first on the path, nothing else supplied."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    code = f"import sys; sys.path.insert(0, {str(_DIR)!r}); import {script}"
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-600:]


@pytest.mark.parametrize("script", SCRIPTS)
def test_no_script_carries_its_own_sys_path_patch(script):
    """The one bootstrap is ``_bootstrap``; a per-file ``sys.path`` insert is the defect class (#19913)."""
    assert "sys.path.insert" not in (_DIR / f"{script}.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("script", SCRIPTS)
def test_usage_strings_name_the_script_that_prints_them(script):
    source = (_DIR / f"{script}.py").read_text(encoding="utf-8")
    named = re.findall(r"logger\.info\(\"[^\"]*python (\w+\.py)", source)
    assert set(named) <= {f"{script}.py"}, named
    program = re.findall(r"USAGE_PROGRAM_NAME = \"(\w+\.py)\"", source)
    assert set(program) <= {f"{script}.py"}, program


def test_rewriters_select_only_the_canonical_rewrite_subset():
    tool_base = _load("tool_base")
    playwright = _load("playwright_sanitizer")
    expected = (".htm", ".html")
    assert tool_base.SecurityFixToolBase._HTML_EXTENSIONS == expected
    assert playwright._HTML_EXTENSIONS == expected
    assert not {".xhtml", ".shtml"} & set(tool_base.SecurityFixToolBase._HTML_EXTENSIONS)


def test_rewrite_subset_is_derived_from_the_canonical_html_set():
    _load("tool_base")
    from utils.file_categorization import HTML_EXTENSIONS
    from utils.file_types import HTML_REWRITE_EXTENSIONS

    assert HTML_REWRITE_EXTENSIONS < HTML_EXTENSIONS


def _deep_agent():
    _load("tool_base")
    return _load("security_deep_sanitizer").DeepSecurityFixAgent()


HAND_WRITTEN = "// React component\nconst el = document.getElementById('x');\nel.innerHTML = userInput;\n"
MINIFIED_BUNDLE = "var a=1,b=2;" * 30 + "e.innerHTML=t,n.r(e,t);" + "var a=1,b=2;" * 30 + "\n"


def test_innerhtml_beside_a_framework_name_is_reported_in_hand_written_code():
    agent = _deep_agent()
    found = agent.scan_for_vulnerabilities(HAND_WRITTEN, "src/app.js")
    assert any("innerHTML" in v["match"] for v in found)


def test_a_framework_name_inside_the_match_is_not_a_reason_to_skip_it():
    agent = _deep_agent()
    name = next(n for n in agent.xss_patterns if "innerHTML" in n)
    assert agent.analyze_context_safety("innerHTML = React.state", name) is False


def test_a_minified_min_js_bundle_is_skipped():
    agent = _deep_agent()
    assert agent.scan_for_vulnerabilities(MINIFIED_BUNDLE, "dist/app.min.js") == []


def test_minified_shape_without_a_path_signal_is_reported():
    agent = _deep_agent()
    assert agent.scan_for_vulnerabilities(MINIFIED_BUNDLE, "dist/app.js")


@pytest.mark.parametrize("path", ["static/vendor/lib.js", "node_modules/x/index.js"])
def test_a_minified_file_in_a_vendored_dir_is_skipped(path):
    agent = _deep_agent()
    assert agent.scan_for_vulnerabilities(MINIFIED_BUNDLE, path) == []


def test_a_scan_root_under_a_vendor_ancestor_is_still_scanned():
    agent = _deep_agent()
    root = "/x/vendor/proj"
    assert agent.scan_for_vulnerabilities(MINIFIED_BUNDLE, "/x/vendor/proj/src/app.js", root)
    assert agent.scan_for_vulnerabilities(MINIFIED_BUNDLE, "/x/vendor/proj/vendor/lib.js", root) == []


def test_hand_written_innerhtml_on_a_long_comma_padded_line_is_reported():
    agent = _deep_agent()
    line = "el.innerHTML = userInput; // " + ", ".join(f"c{i}" for i in range(120)) + "\n"
    assert len(line) > 200
    assert agent.scan_for_vulnerabilities(line, "src/app.js")
    assert agent.scan_for_vulnerabilities(line, "src/app.min.js")  # spaced prose is not minified shape


@pytest.mark.parametrize("name", ["page.xhtml", "page.shtml", "PAGE.XHTML"])
@pytest.mark.parametrize(
    "module, cls", [("security_sanitizer", "SecurityFixAgent"), ("security_deep_sanitizer", "DeepSecurityFixAgent")]
)
def test_an_explicit_xhtml_or_shtml_target_is_never_rewritten(tmp_path, name, module, cls):
    """A directory scan skips these; an explicit file target is held to the same rule (#19914)."""
    _load("tool_base")
    agent = getattr(_load(module), cls)()
    page = tmp_path / name
    original = "<!DOCTYPE html><html><head></head><body></body></html>\n"
    page.write_text(original, encoding="utf-8")
    agent.run(str(page))
    assert page.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [page]  # no backup, no report: nothing was processed


def test_an_explicit_html_target_is_still_a_target():
    _load("tool_base")
    agent = _load("security_deep_sanitizer").DeepSecurityFixAgent()
    assert agent._explicit_file_targets("page.html") == ["page.html"]


@pytest.mark.parametrize(
    "var, value, attr, expected",
    [
        ("AUTOBOT_MINIFIED_MIN_LENGTH", "invalid", "MINIFIED_MIN_LENGTH", 200),
        ("AUTOBOT_MINIFIED_MIN_COMMAS", "", "MINIFIED_MIN_COMMAS", 10),
        ("AUTOBOT_MINIFIED_MAX_WHITESPACE_RATIO", "nope", "MINIFIED_MAX_WHITESPACE_RATIO", 0.1),
        ("AUTOBOT_MINIFIED_MIN_LENGTH", "350", "MINIFIED_MIN_LENGTH", 350),
        ("AUTOBOT_MINIFIED_MAX_WHITESPACE_RATIO", "0.25", "MINIFIED_MAX_WHITESPACE_RATIO", 0.25),
    ],
)
def test_a_malformed_minified_setting_falls_back_instead_of_failing_the_import(monkeypatch, var, value, attr, expected):
    monkeypatch.setenv(var, value)
    assert getattr(_load("tool_base"), attr) == expected


def test_scan_pattern_classifies_a_long_minified_line_once_for_all_its_matches(monkeypatch):
    _load("tool_base")
    sanitizer = _load("security_deep_sanitizer").DeepSecurityFixAgent()
    calls = []
    monkeypatch.setattr(sanitizer, "is_minified_library_code", lambda line: calls.append(1) or True)
    info = {"pattern": r"\.innerHTML\s*=", "severity": Severity.HIGH.value}
    assert sanitizer._scan_pattern("a.innerHTML=x;" * 50, "p", info, "lib/app.min.js", "") == []
    assert len(calls) == 1
