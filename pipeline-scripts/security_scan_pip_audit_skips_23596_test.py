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


@pytest.fixture
def osv_args(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    # pip-audit's own skip row: name and skip_reason only, no version (pip_audit/_format/json.py).
    dep = {"name": "pillow", "skip_reason": "absent from PyPI"}
    report = _write(tmp_path / "pip.json", {"dependencies": [dep]})
    installed = _write(tmp_path / "installed.json", {"Pillow": "13.1.0.dev0", "My._Pkg": "1"})
    return [
        *["--format", "pip-audit", "--report", str(report), "--title", "t", "--fail-on", "any"],
        "--installed-versions",
        str(installed),
        "--osv-report",
        str(tmp_path / "osv.json"),
    ]


class TestSkippedDependencies:
    @staticmethod
    def _argv(report):
        return ["--format", "pip-audit", "--report", str(report), "--title", "t", "--fail-on", "any"]

    def test_skipped_dependencies_fail_and_all_appear_in_summary(self, tmp_path, monkeypatch, capsys):
        summary = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        deps = [{"name": "pillow", "skip_reason": "version absent from PyPI"}]
        deps.extend({"name": f"local-{i}", "skip_reason": "direct URL"} for i in range(11))
        report = _write(tmp_path / "pip.json", {"dependencies": deps})

        assert main(self._argv(report)) == 1
        assert "pillow" in capsys.readouterr().out
        markdown = summary.read_text(encoding="utf-8")
        assert "**FAIL** — 12 unallowed" in markdown
        assert "Skipped dependencies" in markdown
        assert "`pillow` — version absent from PyPI" in markdown
        assert "`local-10` — direct URL" in markdown

    def test_skip_cannot_be_allowed(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        report = _write(tmp_path / "pip.json", [{"name": "local", "skip_reason": "direct URL"}])
        assert main([*self._argv(report), "--allow-id", "pip-audit-skip"]) == 1
        assert "**FAIL** — 1 unallowed" in capsys.readouterr().out

    def test_osv_clears_only_matching_clean_skips(self, osv_args, capsys):
        extra = {"name": "My._Pkg", "skip_reason": "missing"}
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
            [],
            [{"name": "pillow", "version": "13.1.0", "vulns": []}],  # version mismatch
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
        _write(
            primary,
            [
                {"name": "pillow", "skip_reason": "absent"},
                {"name": "pillow", "version": "13.1.0.dev0", "vulns": [vuln]},
            ],
        )
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": [vuln]}])
        assert main(osv_args) == 1
        assert "2 unallowed" in capsys.readouterr().out


class TestFailClosedEvidence:
    def test_osv_error_document_fails_the_gate(self, osv_args, capsys):
        _write(Path(osv_args[3]), [])
        _write(Path(osv_args[-1]), {"error": "offline"})
        assert main(osv_args) == 1
        assert "::error::" in capsys.readouterr().err

    def test_version_unknown_keeps_skip(self, osv_args, tmp_path, capsys):
        _write(Path(osv_args[osv_args.index("--installed-versions") + 1]), {"other": "1"})
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": []}])
        assert main(osv_args) == 1
        assert "`pillow` — absent from PyPI" in capsys.readouterr().out

    def test_installed_version_mismatch_keeps_skip(self, osv_args, capsys):
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "12.0.0", "vulns": []}])
        assert main(osv_args) == 1
        assert "`pillow==13.1.0.dev0` — absent from PyPI" in capsys.readouterr().out

    @pytest.mark.parametrize("installed", [{"pillow": "12.0.0"}, {"other": "1"}])
    def test_skip_naming_its_own_version_still_needs_installed_agreement(self, osv_args, installed):
        _write(Path(osv_args[3]), [{"name": "pillow", "version": "13.1.0.dev0", "skip_reason": "x"}])
        _write(Path(osv_args[osv_args.index("--installed-versions") + 1]), installed)
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": []}])
        assert main(osv_args) == 1

    def test_installed_evidence_is_required_to_clear(self, osv_args, capsys):
        i = osv_args.index("--installed-versions")
        argv = osv_args[:i] + osv_args[i + 2 :]
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0", "vulns": []}])
        assert main(argv) == 1

    def test_unreadable_installed_evidence_fails(self, osv_args, capsys):
        _write(Path(osv_args[osv_args.index("--installed-versions") + 1]), "[1]")
        _write(Path(osv_args[-1]), [])
        assert main(osv_args) == 1
        assert "installed-version evidence" in capsys.readouterr().err

    @pytest.mark.parametrize("vulns", [None, False, "x", {"id": "A"}])
    def test_non_list_vulns_in_primary_report_fails(self, tmp_path, monkeypatch, capsys, vulns):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        report = _write(tmp_path / "pip.json", [{"name": "a", "version": "1", "vulns": vulns}])
        argv = ["--format", "pip-audit", "--report", str(report), "--title", "t", "--fail-on", "any"]
        assert main(argv) == 1
        assert "non-list `vulns`" in capsys.readouterr().err


class TestResolvedRowsNeedEvidence:
    def test_resolved_primary_row_without_vulns_fails(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        report = _write(tmp_path / "pip.json", [{"name": "a", "version": "1"}])
        argv = ["--format", "pip-audit", "--report", str(report), "--title", "t", "--fail-on", "any"]
        assert main(argv) == 1
        assert "non-list `vulns`" in capsys.readouterr().err

    def test_osv_row_without_version_cannot_clear_a_skip(self, osv_args, capsys):
        _write(Path(osv_args[-1]), [{"name": "pillow", "vulns": []}])
        assert main(osv_args) == 1
        assert "`pillow==13.1.0.dev0` — absent from PyPI" in capsys.readouterr().out

    def test_equivalent_names_with_conflicting_versions_fail(self, osv_args, capsys):
        _write(Path(osv_args[osv_args.index("--installed-versions") + 1]), {"My_Pkg": "1", "my-pkg": "2"})
        _write(Path(osv_args[-1]), [])
        assert main(osv_args) == 1
        assert "conflicting installed versions" in capsys.readouterr().err

    def test_collector_normalises_and_rejects_conflicts(self, tmp_path, monkeypatch):
        import importlib.metadata as metadata

        import pip_audit_osv as osv

        def dist(name, version):
            return type("D", (), {"metadata": {"Name": name}, "version": version})()

        monkeypatch.setattr(metadata, "distributions", lambda: [dist("Foo_Bar", "1"), dist("foo.bar", "1")])
        assert osv.collect_installed() == {"foo-bar": "1"}
        out = tmp_path / "o.json"
        assert osv.main([str(out)]) == 0 and json.loads(out.read_text()) == {"foo-bar": "1"}
        monkeypatch.setattr(metadata, "distributions", lambda: [dist("Foo_Bar", "1"), dist("foo.bar", "2")])
        assert osv.main([str(out)]) == 1

    def test_osv_resolved_row_without_vulns_fails(self, osv_args, capsys):
        _write(Path(osv_args[-1]), [{"name": "pillow", "version": "13.1.0.dev0"}])
        assert main(osv_args) == 1
        assert "non-list `vulns`" in capsys.readouterr().err
