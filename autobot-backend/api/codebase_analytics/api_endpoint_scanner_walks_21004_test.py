# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The endpoint scanners walk once, with the shared exclusions judged below the root (#21004)."""

from pathlib import Path

from api.codebase_analytics import api_endpoint_scanner as scanner_mod

ROUTE = '@router.get("/%s")\ndef handler(): ...\n'


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _count_walks(monkeypatch) -> list:
    walks: list = []
    real = scanner_mod.discover_files

    def counting(directory, *args):
        walks.append(Path(directory))
        return real(directory, *args)

    monkeypatch.setattr(scanner_mod, "discover_files", counting)
    return walks


def test_backend_root_below_skipped_names_is_read_and_api_is_walked_once(tmp_path, monkeypatch):
    root = tmp_path / "tests" / "archive" / "checkout"
    _write(root / "api" / "chat.py", ROUTE % "kept")
    _write(root / "api" / "venv" / "vendored.py", ROUTE % "skipped")
    walks = _count_walks(monkeypatch)

    endpoints = scanner_mod.BackendEndpointScanner(project_root=root).scan_all_endpoints()

    assert [e.path.rsplit("/", 1)[-1] for e in endpoints] == ["kept"]
    assert walks == [root / "api"]


def test_frontend_root_below_node_modules_is_read_in_one_walk(tmp_path, monkeypatch):
    root = tmp_path / "node_modules" / "checkout"
    source = root / "autobot-frontend" / "src"
    _write(source / "a.ts", 'api.get("/kept-ts");\n')
    _write(source / "b.vue", 'api.get("/kept-vue");\n')
    _write(source / "dist" / "c.js", 'api.get("/skipped");\n')
    walks = _count_walks(monkeypatch)

    calls = scanner_mod.FrontendAPICallScanner(project_root=root).scan_all_calls()

    assert {c.path for c in calls} == {"/kept-ts", "/kept-vue"}
    assert walks == [source]
