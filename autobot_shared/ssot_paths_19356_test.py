# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SSOT settings modules import, and say so once, when no project root is determinable (#19356)."""

from __future__ import annotations

import ast
import logging
import subprocess  # nosec B404  # fixed argv
import sys
from pathlib import Path

import pytest

from autobot_shared import paths, ssot_paths
from autobot_shared.ast_own_scope import scope_nodes
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.logging_once import reset_log_once
from autobot_shared.testfile_names import is_test_filename

_REPO = Path(__file__).resolve().parents[1]

#: Every ``ssot*.py`` settings module, not only the two that used to hold the constant.
_SSOT_MODULES = sorted(p for p in (_REPO / "autobot_shared").glob("ssot_*.py") if not is_test_filename(p.name))

_PROBE = """
import autobot_shared.paths as paths

def _undeterminable():
    raise paths.ProjectRootUndeterminable("simulated: no project root")

paths.project_root = _undeterminable
import autobot_shared.ssot_config as ssot_config
from autobot_shared.ssot_constants import PathConstants
from autobot_shared.ssot_hosted_models import _HostedModelOverrides
from autobot_shared.ssot_tls import TLSConfig

for model in (ssot_config.AutoBotConfig, ssot_config.MiscConfig, ssot_config.FeatureConfig, TLSConfig):
    print(model.model_config["env_file"])
print(_HostedModelOverrides.model_config["env_file"])
print(PathConstants.PROJECT_ROOT)
"""


def _undeterminable() -> Path:
    raise paths.ProjectRootUndeterminable("no root here")


def test_the_ssot_imports_without_a_project_root_and_logs_once() -> None:
    result = subprocess.run(  # nosec B603
        [sys.executable, "-c", _PROBE],
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(_REPO)},
        cwd="/",
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.split() == [f"{FLEET_INSTALL_ROOT}/.env"] * 5 + [FLEET_INSTALL_ROOT]
    assert result.stderr.count("No project root is determinable") == 1, result.stderr[-2000:]


def test_the_fallback_answers_only_when_undeterminable(monkeypatch, tmp_path, caplog) -> None:
    reset_log_once(ssot_paths.logger)
    with caplog.at_level(logging.WARNING, logger=ssot_paths.logger.name):
        monkeypatch.setattr(paths, "project_root", lambda: tmp_path)
        assert ssot_paths.ssot_env_file() == str(tmp_path / ".env")
        assert not caplog.records

        monkeypatch.setattr(paths, "project_root", _undeterminable)
        assert ssot_paths.ssot_project_root() == Path(FLEET_INSTALL_ROOT)
        assert ssot_paths.ssot_env_file() == f"{FLEET_INSTALL_ROOT}/.env"
        assert len(caplog.records) == 1
    reset_log_once(ssot_paths.logger)


def test_a_root_that_is_the_install_root_is_not_reported_as_a_fallback(monkeypatch, caplog) -> None:
    """A real install resolves to the same path; only the fallback is worth a warning."""
    reset_log_once(ssot_paths.logger)
    monkeypatch.setattr(paths, "project_root", lambda: Path(FLEET_INSTALL_ROOT))
    with caplog.at_level(logging.WARNING, logger=ssot_paths.logger.name):
        assert ssot_paths.ssot_project_root() == Path(FLEET_INSTALL_ROOT)
    assert not caplog.records


def test_an_override_naming_another_checkout_still_raises(monkeypatch) -> None:
    """The fallback is for "no root", never for "the wrong root" (#18101)."""

    def _mismatch() -> Path:
        raise paths.ProjectRootOverrideMismatch("another checkout")

    monkeypatch.setattr(paths, "project_root", _mismatch)
    with pytest.raises(paths.ProjectRootOverrideMismatch):
        ssot_paths.ssot_project_root()


#: The resolvers in ``autobot_shared.paths`` that raise when no root is determinable.
_RAISING = frozenset({"project_root", "install_base_dir", "infrastructure_dir", "backend_templates_dir"})
_NAMED_FALLBACKS = frozenset({"fallback_root", "when_undeterminable"})


def _raises_without_a_root(node: ast.AST) -> bool:
    """A call to a raising resolver that names no fallback of its own."""
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
    return name in _RAISING and not _NAMED_FALLBACKS & {keyword.arg for keyword in node.keywords}


def _import_time_root_calls(source: str) -> list[int]:
    """Lines where a raising resolver runs while the module is imported (not inside a function or lambda)."""
    executed = scope_nodes(ast.parse(source), enter=(ast.ClassDef,))
    return sorted(node.lineno for node in executed if _raises_without_a_root(node))


def test_no_ssot_module_calls_the_raising_resolver_at_import() -> None:
    assert {"ssot_config.py", "ssot_tls.py"} <= {p.name for p in _SSOT_MODULES}
    offenders = {p.name: lines for p in _SSOT_MODULES if (lines := _import_time_root_calls(p.read_text("utf-8")))}
    assert not offenders, f"use ssot_paths.ssot_env_file() / ssot_project_root() instead: {offenders}"


def test_the_import_time_detector_sees_the_retired_forms() -> None:
    assert _import_time_root_calls("PROJECT_ROOT = project_root()\n") == [1]
    assert _import_time_root_calls("class C:\n    env = str(project_root() / '.env')\n") == [2]
    assert _import_time_root_calls("class C:\n    base = install_base_dir()\n") == [2]
    assert _import_time_root_calls("def f(root=project_root()):\n    return root\n") == [1]
    assert _import_time_root_calls("def f():\n    return project_root()\n") == []
    assert _import_time_root_calls("class C:\n    c = infrastructure_dir(fallback_root=ROOT)\n") == []
    assert _import_time_root_calls("class C:\n    d = Field(default_factory=lambda: project_root())\n") == []
