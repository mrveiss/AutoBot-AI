# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A sub-script stopped by the time limit is an error in the result, and the limit is a setting (#14582)."""

from repo_tests._paths import repo_root

from autobot_shared.env_registry import REGISTRY
from autobot_shared.testkit.module_loader import load_module_from_path

_SETTING = "AUTOBOT_CODE_ANALYSIS_SCRIPT_TIMEOUT_SECONDS"
_MODULE_PATH = repo_root() / "autobot-infrastructure" / "shared" / "scripts" / "run_code_analysis.py"


def _load(name: str):
    return load_module_from_path(name, _MODULE_PATH, transient=True)


def test_the_limit_is_the_registered_setting(monkeypatch):
    monkeypatch.delenv(_SETTING, raising=False)
    assert _load("run_code_analysis_default_14582")._SUBPROCESS_TIMEOUT_SECONDS == REGISTRY[_SETTING].default
    monkeypatch.setenv(_SETTING, "7")
    assert _load("run_code_analysis_env_14582")._SUBPROCESS_TIMEOUT_SECONDS == 7


def test_a_script_stopped_by_the_limit_is_reported_as_timed_out(tmp_path, monkeypatch):
    monkeypatch.setenv(_SETTING, "0.2")
    rca = _load("run_code_analysis_slow_14582")
    (tmp_path / "analyze_architecture.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(rca, "_ANALYSIS_SCRIPTS_DIR", tmp_path)
    result = rca.run_full_analysis(str(tmp_path), "architecture")
    assert result["status"] == "error"
    assert result["failed_analyses"] == ["architecture"]
    assert "timed out after 0.2s" in result["architecture"]["error"]
