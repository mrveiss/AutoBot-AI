#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Planted violations for the #22290 layer and environment-read ratchet."""

from __future__ import annotations

from pathlib import Path

import pytest

from autobot_shared.isolated_git import git, make_repo
from tools.lint import check_layer_boundaries as guard

# The guard's own copies: it imports its siblings bare, and a `tools.lint.` twin has a different VacuousScan.
from _check_harness import VacuousScan, run_check  # isort: skip

_NAMESPACE = frozenset({"api", "llc", "services", "chat_workflow", "knowledge", "config", "constants", "utils"})
_CHAT = "autobot-backend/chat_workflow/x.py"
_SERVICE = "autobot-backend/services/x.py"
_SHARED = "autobot_shared/x.py"
_FOUNDATION_RULE = "foundation-imports-backend"


def _rules(rel: str, source: str) -> list[str]:
    return sorted(rule for rule, _line, _detail in guard.file_findings(rel, source, _NAMESPACE))


@pytest.mark.parametrize(
    ("rel", "source", "expected"),
    [
        pytest.param(_SHARED, "from services.a import b", [_FOUNDATION_RULE], id="shared-service"),
        pytest.param("autobot-backend/config/x.py", "import utils.a", [_FOUNDATION_RULE], id="config-utils"),
        pytest.param(_CHAT, "from llc.agent_tools import X", ["imports-module"], id="base-llc"),
        pytest.param(_CHAT, "def f():\n    import llc.kb", ["imports-module"], id="base-lazy"),
        pytest.param(_CHAT, "from api import codebase_analytics", ["imports-module"], id="base-analytics"),
        pytest.param(_CHAT, "importlib.import_module('llc.kb')", ["imports-module"], id="base-by-string"),
        pytest.param(
            "autobot-backend/orchestration/agent_registry.py",
            "import llc",
            ["imports-module"],
            id="agent-registry",
        ),
        pytest.param(_SERVICE, "from llc.models import x", ["imports-module"], id="service-llc"),
        pytest.param(_SERVICE, "from api.schemas import x", ["imports-api"], id="service-api"),
        pytest.param(_CHAT, "import api.chat", ["imports-api"], id="base-api"),
        pytest.param(_SHARED, "import llc", [_FOUNDATION_RULE, "imports-module"], id="foundation-llc"),
        pytest.param("autobot-backend/agents/x.py", "from llc import a", ["imports-module"], id="unlayered-llc"),
        pytest.param("autobot-backend/celery_app.py", "import llc.storage_root", ["imports-module"], id="flat-llc"),
        pytest.param("autobot-backend/api/x.py", "from llc import a", ["imports-module"], id="api-llc"),
        pytest.param("autobot-backend/api/x.py", "from .codebase_analytics import a", ["imports-module"], id="rel"),
        pytest.param(_CHAT, "from services.ai_line_view import a", ["imports-module"], id="module-file"),
        pytest.param(_CHAT, "from services import ai_line_change_proposal", ["imports-module"], id="proposal"),
        pytest.param(
            "autobot-backend/api/x.py",
            "import services.source_run_record_cleanup_proposals",
            ["imports-module"],
            id="run-record-proposals",
        ),
        pytest.param(
            "autobot-backend/api/user_management/x.py",
            "from ..codebase_analytics import a",
            ["imports-module"],
            id="parent-relative",
        ),
        pytest.param(
            "autobot-backend/api/__init__.py", "from .codebase_analytics import a", ["imports-module"], id="init"
        ),
        pytest.param(
            _CHAT, "from importlib import import_module as im\nim('llc.kb')", ["imports-module"], id="alias-string"
        ),
        pytest.param(_CHAT, "import_module(name='llc.kb')", ["imports-module"], id="keyword-string"),
        pytest.param(
            _CHAT, "if TYPE_CHECKING:\n    pass\nelse:\n    import llc", ["imports-module"], id="type-checking-else"
        ),
        pytest.param(
            _CHAT,
            "from typing import TYPE_CHECKING as TC\nif TC:\n    pass\nelse:\n    import llc",
            ["imports-module"],
            id="type-checking-alias-else",
        ),
        pytest.param(
            _CHAT,
            "from typing import TYPE_CHECKING as TC\ndef f(TC):\n    if TC:\n        import llc",
            ["imports-module"],
            id="not-type-checking",
        ),
        pytest.param(
            _CHAT,
            "from typing import TYPE_CHECKING as TC\nTC = True\nif TC:\n    import llc",
            ["imports-module"],
            id="type-checking-alias-reassigned",
        ),
        *(
            pytest.param(
                _CHAT,
                f"from typing import TYPE_CHECKING as TC\n{rebinding}\nif TC:\n    import llc",
                ["imports-module"],
                id=f"type-checking-alias-rebound-by-{how}",
            )
            for how, rebinding in {
                "from-import": "from config import ENABLED as TC",
                "import": "import config as TC",
                "def": "def TC(): ...",
                "class": "class TC: ...",
                "except": "try: ...\nexcept Exception as TC: ...",
            }.items()
        ),
        pytest.param(
            _CHAT,
            "from typing import TYPE_CHECKING as TC\ndef f(TC=True):\n    if TC:\n        import llc",
            ["imports-module"],
            id="type-checking-alias-is-a-parameter",
        ),
        pytest.param(
            _CHAT,
            "def f():\n    from os import getenv as load\n    load('A')\n"
            "def g():\n    from importlib import import_module as load\n    load('llc.kb')",
            # a name with two kinds in the file counts as both at every call, so g() is an env read as well
            [guard.ENV_RULE, guard.ENV_RULE, "imports-module"],
            id="one-name-two-kinds",
        ),
        pytest.param(
            "autobot-backend/api/x.py", "importlib.import_module('l' 'lc.kb')", ["imports-module"], id="split-string"
        ),
    ],
)
def test_a_planted_violation_is_flagged(rel: str, source: str, expected: list[str]) -> None:
    assert _rules(rel, source) == expected


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        pytest.param(_SHARED, "from autobot_shared.a import b\nimport os", id="shared-shared"),
        pytest.param("autobot-backend/config/x.py", "from constants.a import B", id="config-constants"),
        pytest.param(_CHAT, "from services.a import b\nfrom knowledge import c", id="base-downward"),
        pytest.param(_CHAT, "from .llc import x", id="relative"),
        pytest.param(_CHAT, "from ...llc import x", id="above-the-backend"),
        pytest.param("autobot-backend/celery_app.py", "from ..llc import x", id="above-from-a-flat-file"),
        pytest.param("autobot-backend/chat_workflow/__init__.py", "from .llc import x", id="init-own-package"),
        pytest.param(_CHAT, "if TYPE_CHECKING:\n    from llc.models import X", id="type-checking"),
        pytest.param("autobot-backend/llc/x.py", "from api.a import b\nfrom llc import c", id="module-anything"),
        pytest.param("autobot-backend/api/x.py", "from api.a import b\nfrom services import c", id="api-anything"),
        pytest.param("autobot-backend/agents/x.py", "from api.a import b", id="unlayered-api"),
        pytest.param(_CHAT, "if typing.TYPE_CHECKING:\n    import llc", id="typing-type-checking"),
        pytest.param(_CHAT, "from typing import TYPE_CHECKING as TC\nif TC:\n    import llc", id="type-checking-alias"),
        pytest.param(
            _CHAT, "from importlib import import_module as im\ndef f(im):\n    im('llc.kb')", id="hidden-importer"
        ),
    ],
)
def test_an_allowed_import_is_not_flagged(rel: str, source: str) -> None:
    assert _rules(rel, source) == []


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("import os\nos.getenv('A')", id="getenv"),
        pytest.param("import os\nos.environ.get('A')", id="environ-get"),
        pytest.param("import os\nx = os.environ['A']", id="subscript"),
        pytest.param("import os\nx = os.environ.copy()", id="copy"),
        pytest.param("import os as _os\n_os.getenv('A')", id="module-alias"),
        pytest.param("from os import getenv as read\nread('A')", id="member-alias"),
        pytest.param("from os import environ\nx = 'A' in environ", id="environ-member"),
        pytest.param("import os\nos.environ['A'] += ':x'", id="augmented"),
        pytest.param("def f():\n    import os.path\n    return os.getenv('A')", id="submodule-import"),
    ],
)
def test_every_spelling_of_an_environment_read_is_flagged(source: str) -> None:
    assert _rules(_SERVICE, source) == [guard.ENV_RULE]


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        pytest.param(_SERVICE, "import os\nos.environ['A'] = '1'\ndel os.environ['A']", id="writes"),
        pytest.param(_SERVICE, "import os\nos.environ.update({})", id="update"),
        pytest.param(_SERVICE, "# os.getenv('A')\nx = 'os.environ'", id="text"),
        pytest.param("autobot_shared/ssot_config.py", "import os\nos.getenv('A')", id="ssot-config"),
        pytest.param("autobot_shared/env_utils.py", "import os\nos.getenv('A')", id="env-utils"),
        pytest.param(_SERVICE, "from autobot_shared.env_utils import env_bool\nenv_bool('A')", id="typed-reader"),
    ],
)
def test_a_write_or_an_ssot_read_is_not_flagged(rel: str, source: str) -> None:
    assert _rules(rel, source) == []


_READER = "from os import getenv as read\ndef env():\n    return read('A')\n"


@pytest.mark.parametrize(
    ("addition", "reads"),
    [
        pytest.param("def f(read):\n    return read('B')", 1, id="parameter"),
        pytest.param("f = lambda read: read('B')", 1, id="lambda-parameter"),
        pytest.param("def f(read):\n    def g():\n        return read('B')", 1, id="closure-over-a-parameter"),
        pytest.param("def f():\n    return read('B')", 2, id="same-alias"),
        pytest.param("def f(x=read('B')):\n    read = x", 2, id="default-runs-outside"),
        pytest.param("def f(read=read):\n    return read('B')", 3, id="default-is-the-alias"),
        pytest.param("def f():\n    read = read_file\n    return read('B')", 2, id="local-counts"),
        pytest.param("def f():\n    from files import read as r\n    return read('B')", 2, id="another-import"),
        pytest.param("class C:\n    read = read('B')", 2, id="class-attribute"),
        pytest.param("def f(read):\n    from os import getenv as read\n    return read('B')", 2, id="imported-again"),
    ],
)
def test_only_a_required_parameter_hides_an_alias(addition: str, reads: int) -> None:
    assert _rules(_SERVICE, _READER + addition) == [guard.ENV_RULE] * reads


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("import os\ndef f():\n    import os as _os\n    os.getenv('A')", id="second-alias"),
        pytest.param("def f():\n    os = __import__('os')\n    os.getenv('A')", id="rebound-to-itself"),
        pytest.param(
            "def f():\n    global read\n    from os import getenv as read\ndef g():\n    read('A')", id="global-import"
        ),
    ],
)
def test_a_rebinding_does_not_hide_a_read(source: str) -> None:
    assert _rules(_SERVICE, source) == [guard.ENV_RULE]


def test_only_top_level_shared_modules_are_the_ssot() -> None:
    assert not guard.is_ssot("autobot-backend/config/ssot_x.py")
    assert not guard.is_ssot("autobot_shared/redis_management/env_utils.py")


@pytest.mark.parametrize(
    "rel",
    [
        pytest.param("autobot-backend/services/x_test.py", id="suffix"),
        pytest.param("autobot-backend/tests/helper.py", id="tests-dir"),
        pytest.param("autobot-backend/testkit/helper.py", id="testkit"),
        pytest.param("autobot-slm-backend/services/x.py", id="other-service"),
    ],
)
def test_tests_and_other_trees_are_out_of_scope(rel: str) -> None:
    assert not guard.layer_in_scope(rel)


_KEY = (_SERVICE, guard.ENV_RULE)


@pytest.mark.parametrize(
    ("found", "allowed", "marker"),
    [
        pytest.param(1, 0, "baseline allows 0, found 1", id="new"),
        pytest.param(2, 1, "baseline allows 1, found 2", id="one-more"),
        pytest.param(0, 1, "stale", id="fixed"),
        pytest.param(1, 2, "stale", id="one-fixed"),
    ],
)
def test_a_count_that_differs_from_the_baseline_fails(found: int, allowed: int, marker: str) -> None:
    hits = {_KEY: [(line, "read") for line in range(1, found + 1)]} if found else {}
    findings = guard.compare_layer_counts(hits, {_KEY: allowed} if allowed else {}, None)
    assert findings and marker in findings[0]


def test_an_exact_count_passes_and_a_changed_files_run_ignores_other_rows() -> None:
    assert guard.compare_layer_counts({_KEY: [(1, "read")]}, {_KEY: 1}, None) == []
    assert guard.compare_layer_counts({}, {_KEY: 1}, {_CHAT}) == []


@pytest.mark.parametrize(
    "row",
    [
        pytest.param("a.py\tno-such-rule\t1", id="unknown-rule"),
        pytest.param("a.py\timports-api\t0", id="zero"),
        pytest.param("a.py\timports-api", id="short"),
        pytest.param("a.py\timports-api\t1\na.py\timports-api\t2", id="repeated"),
        pytest.param("a.py\timports-api\t1\t", id="trailing-tab"),
    ],
)
def test_a_bad_baseline_row_is_refused(tmp_path: Path, row: str) -> None:
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(row + "\n", encoding="utf-8")
    with pytest.raises(VacuousScan):
        guard.load_layer_baseline(baseline)


def test_a_row_may_carry_a_comment() -> None:
    assert guard.parse_layer_baseline("a.py\timports-api\t1  # why") == {("a.py", "imports-api"): 1}


def _tree(root: Path, files: dict[str, str], baseline: str = "") -> Path:
    """A repository with one empty file under every layer prefix, plus *files*."""
    make_repo(root)
    seeds = {
        prefix + ("seed.py" if prefix.endswith(("/", "_")) else ""): ""
        for prefixes in guard.LAYERS.values()
        for prefix in prefixes
    }
    for rel, text in {**seeds, guard.BASELINE_REL: baseline, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    return root


def test_the_full_sweep_and_a_changed_files_run_both_fail_on_a_new_violation(tmp_path: Path) -> None:
    root = _tree(tmp_path, {_CHAT: "from llc import a\n", "autobot-backend/llc/a.py": ""})
    for argv in ([], [_CHAT]):
        _reached, findings = guard.collect_layer_findings(argv, root)
        assert len(findings) == 1 and f"{_CHAT}:1: [imports-module]" in findings[0]


def test_a_changed_baseline_runs_the_full_sweep(tmp_path: Path) -> None:
    root = _tree(tmp_path, {}, baseline=f"{_CHAT}\timports-module\t1\n")
    _reached, findings = guard.collect_layer_findings([guard.BASELINE_REL], root)
    assert len(findings) == 1 and "stale" in findings[0]


def test_a_changed_files_run_on_a_fixed_file_fails_and_names_the_edit(tmp_path: Path) -> None:
    root = _tree(tmp_path, {_CHAT: ""}, baseline=f"{_CHAT}\timports-module\t1\n")
    _reached, findings = guard.collect_layer_findings([_CHAT], root)
    assert len(findings) == 1 and findings[0].endswith("delete it")


def test_a_stale_row_above_zero_names_the_new_row() -> None:
    findings = guard.compare_layer_counts({_KEY: [(1, "read")]}, {_KEY: 2}, None)
    assert findings[0].endswith(f"{_SERVICE}\t{guard.ENV_RULE}\t1")


def test_an_untracked_directory_is_not_part_of_the_backend_namespace(tmp_path: Path) -> None:
    root = _tree(tmp_path, {})
    (root / "autobot-backend/stray").mkdir()
    (root / "autobot-backend/stray/x.py").write_text("", encoding="utf-8")
    assert "stray" not in guard.backend_namespace(root)
    assert "llc" in guard.backend_namespace(root)


def test_a_layer_prefix_that_matches_nothing_is_refused(tmp_path: Path) -> None:
    root = _tree(tmp_path, {})
    git(root, "rm", "-q", "-r", "-f", "autobot-backend/llc")
    with pytest.raises(VacuousScan, match="autobot-backend/llc/"):
        guard.collect_layer_findings([], root)


@pytest.mark.parametrize("seeded", [pytest.param(False, id="empty"), pytest.param(True, id="under-floor")])
def test_an_empty_or_shrunken_enumeration_fails(tmp_path: Path, seeded: bool) -> None:
    if seeded:
        root = _tree(tmp_path, {})
    else:
        root = make_repo(tmp_path)
        (root / "repo_tests").mkdir()
        (root / guard.BASELINE_REL).write_text("", encoding="utf-8")
    assert run_check(guard.HOOK_ID, guard.collect_layer_findings, [], root=root, floor=guard.SCAN_FLOOR) == 2
