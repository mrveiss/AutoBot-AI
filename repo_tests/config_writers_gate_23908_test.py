# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every writer of config.yaml or settings.json goes through the credential-loss check (#23908, #17038).

The scan reads each backend module that names one of the two files and looks at every function in it that writes
a file. It does not see a writer handed the path by another module, one that writes through its own helper, or
whether the check was given the data that is written.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_NAMES_A_CONFIG_FILE = re.compile(r"base_config_file|settings_file|[\"'/]settings\.json|[\"'/]config\.yaml")
_WRITE_CALLS = {"write_atomically", "write_private_file", "write_text", "write_bytes", "_write_settings"}
_WRITE_MODE = re.compile(r"[\"'][wax]b?\+?[\"']")
_CHECK = re.compile(r"refuse_\w*credential_loss")
_MOVE_CALLS = ("os.rename(", "shutil.move(", "shutil.copy")

#: ``(module, function)`` that writes without the check, and why that is right.
_UNCHECKED = {
    ("services/env_secret_copies.py", "_write"): "the approved removal; it refuses to change any other key",
    ("config/sync_ops.py", "restored_on_failure"): "puts back the bytes the file held",
    ("api/settings.py", "_atomic_write_json"): "a generic helper with no production caller (asserted below)",
    ("voice_interface.py", "_recognize"): "writes audio, not a config file",
    ("benchmarks/benchmark_belief_state.py", "generate_report"): "writes a report, not a config file",
}


def _is_production(relative: str) -> bool:
    folders = relative.split("/")[:-1]
    return not is_test_filename(relative.rsplit("/", 1)[-1]) and not {"tests", "testkit"} & set(folders)


def _backend_modules(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, "autobot-backend/*.py")
    except EmptyEnumeration:
        return []
    return [relative for relative in tracked if _is_production(relative)]


REACH = declare(
    "config-writers-gate-23908",
    discover=_backend_modules,
    what="non-test python source",
    roots=("autobot-backend",),
    growth=300,
    floor=3339,  # mid-window: population 3489, window (3189, 3489); pins until it lands (#19676)
)


def _production_modules():
    for relative in REACH.examined(repo_root()):
        source = (repo_root() / relative).read_text(encoding="utf-8")
        yield relative.removeprefix("autobot-backend/"), source


def _name(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


def _writes(source: str, call: ast.Call) -> bool:
    name = _name(call)
    segment = ast.get_source_segment(source, call) or ""
    if name in _WRITE_CALLS or segment.startswith(_MOVE_CALLS):
        return True
    if name == "replace":  # os.replace, or Path.replace, which takes one argument where str.replace takes two
        return segment.startswith("os.") or len(call.args) == 1
    return name == "open" and bool(_WRITE_MODE.search(segment))


def _unchecked_in(source: str) -> set:
    """The functions of *source* that write a file and never call the check; ``<module>`` for code outside them."""
    tree = parse(source)
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    inside = {id(child) for function in functions for child in ast.walk(function)}
    scopes = [(function.name, list(ast.walk(function))) for function in functions]
    scopes.append(("<module>", [node for node in ast.walk(tree) if id(node) not in inside]))
    found = set()
    for name, nodes in scopes:
        calls = [node for node in nodes if isinstance(node, ast.Call)]
        if any(_writes(source, call) for call in calls) and not any(_CHECK.fullmatch(_name(call)) for call in calls):
            found.add(name)
    return found


def _unchecked_writers() -> set:
    return {
        (relative, name)
        for relative, source in _production_modules()
        if _NAMES_A_CONFIG_FILE.search(source)
        for name in _unchecked_in(source)
    }


@pytest.mark.parametrize(
    "body",
    [
        "path.write_text(text)",
        "os.replace(new, path)",
        "new.replace(path)",
        "shutil.move(new, path)",
        "open(path, 'w').write(text)",
        "path.write_text(text)  # refuse_yaml_credential_loss(before, after)",
    ],
)
def test_the_scan_sees_a_writer_without_the_check(body):
    assert _unchecked_in(f"def save(path, new, text):\n    {body}\n") == {"save"}
    assert _unchecked_in(f"{body}\n") == {"<module>"}


def test_the_scan_accepts_a_checked_writer_and_a_text_replace():
    assert not _unchecked_in("def save(p, t):\n    refuse_yaml_credential_loss(p, t)\n    p.write_text(t)\n")
    assert not _unchecked_in("def show(text):\n    return text.replace('a', 'b')\n")


def test_no_config_writer_skips_the_credential_loss_check():
    new = _unchecked_writers() - set(_UNCHECKED)
    assert not new, f"these write config.yaml or settings.json without refusing a lost credential: {sorted(new)}"


def test_every_listed_exception_is_still_there():
    assert set(_UNCHECKED) <= _unchecked_writers()


def test_no_exception_is_added():
    added = keys_added_over_base(repo_root(), "repo_tests/config_writers_gate_23908_test.py", "_UNCHECKED", _UNCHECKED)
    assert not added, f"put the check inside the new writer instead of listing it: {added}"


def test_the_generic_json_helper_is_still_uncalled():
    callers = [name for name, source in _production_modules() if source.count("_atomic_write_json(") > 0]
    assert callers == ["api/settings.py"]
    source = (repo_root() / "autobot-backend" / "api" / "settings.py").read_text(encoding="utf-8")
    assert source.count("_atomic_write_json(") == 1  # its definition
