#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A dependency pip-audit skipped fails the gate unless an OSV report proves it clean (#23596).

pip-audit cannot look up a direct-URL install or a version absent from PyPI, such as the
pillow fix-commit pin. Such a dependency used to pass the gate unaudited. It is now a
finding that no allowance clears, and only a clean row for the same package and version
in a second, OSV-backed pip-audit report removes it.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("security_scan_gate.py")

_MODULE_NAME = "security_scan_gate"


def _load_script():
    """Load the gate leaving no ``sys.modules`` entry behind (#13337)."""
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


main = _load_script().main


def _write(path: Path, payload) -> Path:
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return path


class TestSkippedDependencies:
    @staticmethod
    def _argv(report):
        return ["--format", "pip-audit", "--report", str(report), "--title", "t", "--fail-on", "any"]

    def test_skipped_dependencies_fail_and_all_appear_in_summary(self, tmp_path, monkeypatch, capsys):
        summary = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        deps = [{"name": "pillow", "version": "13.1.0.dev0", "skip_reason": "version absent from PyPI"}]
        deps.extend({"name": f"local-{i}", "skip_reason": "direct URL"} for i in range(11))
        report = _write(tmp_path / "pip.json", {"dependencies": deps})

        assert main(self._argv(report)) == 1
        assert "pillow" in capsys.readouterr().out
        markdown = summary.read_text(encoding="utf-8")
        assert "**FAIL** — 12 unallowed" in markdown
        assert "Skipped dependencies" in markdown
        assert "`pillow==13.1.0.dev0` — version absent from PyPI" in markdown
        assert "`local-10` — direct URL" in markdown

    def test_skip_cannot_be_allowed(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        report = _write(tmp_path / "pip.json", [{"name": "local", "skip_reason": "direct URL"}])
        assert main([*self._argv(report), "--allow-id", "pip-audit-skip"]) == 1
        assert "**FAIL** — 1 unallowed" in capsys.readouterr().out

    @pytest.fixture
    def osv_args(self, tmp_path, monkeypatch):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        dep = {"name": "pillow", "version": "13.1.0.dev0", "skip_reason": "absent from PyPI"}
        report = _write(tmp_path / "pip.json", {"dependencies": [dep]})
        return [*self._argv(report), "--osv-report", str(tmp_path / "osv.json")]

    def test_osv_clears_only_matching_clean_skips(self, osv_args, capsys):
        extra = {"name": "My._Pkg", "version": "1", "skip_reason": "missing"}
        primary = Path(osv_args[3])
        deps = json.loads(primary.read_text())["dependencies"]
        _write(primary, [*deps, extra, {"name": "local", "skip_reason": "URL"}])
        clean = [
            {"name": "Pillow", "version": "13.1.0.dev0", "vulns": []},
            {"name": "my-pkg", "version": "1", "vulns": []},
        ]
        _write(Path(osv_args[-1]), {"dependencies": clean})
        assert main(osv_args) == 1
        cleared, remaining = capsys.readouterr().out.split("Skipped dependencies remaining")
        assert "Skips cleared by OSV" in cleared and "pillow==13.1.0.dev0" in cleared
        assert "My._Pkg==1" in cleared and "local" in remaining
        _write(primary, deps)
        assert main(osv_args) == 0

    @pytest.mark.parametrize(
        "payload",
        [
            {"error": "offline"},
            [],
            [{"name": "pillow", "version": "13.1.0.dev0"}],
            [{"name": "pillow", "version": "13.1.0", "vulns": []}],
            [{"name": "pillow", "version": "13.1.0.dev0", "skip_reason": "offline", "vulns": []}],
        ],
    )
    def test_osv_incomplete_keeps_skip(self, osv_args, payload, capsys):
        _write(Path(osv_args[-1]), payload)
        assert main(osv_args) == 1
        assert "`pillow==13.1.0.dev0` — absent from PyPI" in capsys.readouterr().out

    def test_osv_advisory_allowance_leaves_skip(self, osv_args, capsys):
        vuln = {"id": "OSV-1", "aliases": ["CVE-1"]}
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": [vuln]}])
        assert main(osv_args) == 1
        output = capsys.readouterr().out
        assert "2 unallowed" in output and "OSV-1" in output
        assert main([*osv_args, "--allow-id", "CVE-1"]) == 1
        assert "1 unallowed" in capsys.readouterr().out

    def test_osv_file_required_even_for_clean_primary(self, osv_args):
        _write(Path(osv_args[3]), [])
        assert main(osv_args) == 1
        Path(osv_args[-1]).mkdir()
        assert main(osv_args) == 1

    @pytest.mark.parametrize(
        "payload",
        ["not json", "[1]", '{"dependencies": ["x"]}', '[{"name": "pillow", "version": "13.1.0.dev0", "vulns": [1]}]'],
    )
    def test_malformed_osv_report_is_a_hard_failure(self, osv_args, payload, capsys):
        Path(osv_args[-1]).write_text(payload, encoding="utf-8")
        assert main(osv_args) == 1
        assert "not readable as an OSV pip-audit report" in capsys.readouterr().err

    def test_osv_report_requires_pip_audit_format(self, osv_args, capsys):
        _write(Path(osv_args[-1]), [])
        argv = list(osv_args)
        argv[argv.index("pip-audit")] = "bandit"
        assert main(argv) == 1
        assert "--osv-report requires --format pip-audit" in capsys.readouterr().err

    def test_osv_advisory_already_in_primary_is_counted_once(self, osv_args, capsys):
        vuln = {"id": "OSV-1", "aliases": []}
        primary = Path(osv_args[3])
        dep = {"name": "pillow", "version": "13.1.0.dev0", "skip_reason": "absent", "vulns": [vuln]}
        _write(primary, [dep])
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": [vuln]}])
        assert main(osv_args) == 1
        assert "2 unallowed" in capsys.readouterr().out
