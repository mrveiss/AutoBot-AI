# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The endpoint scanner lists a route once for every place its router is mounted (#12745)."""

import pytest

from api.codebase_analytics import api_endpoint_scanner as scanner_mod
from code_intelligence.cross_language_patterns.extractors import PythonPatternExtractor


def _scan(root, **modules) -> set:
    """``(method, path)`` of a backend whose registry mounts ``api/hub.py`` at ``/reg``."""
    registry = root / "autobot-backend" / "initialization" / "router_registry"
    registry.mkdir(parents=True, exist_ok=True)
    (root / "autobot-backend" / "api").mkdir(exist_ok=True)
    (registry / "core_routers.py").write_text(
        'from api.hub import router as hub_router\nROUTERS = [(hub_router, "/reg", ["t"], "hub")]\n', encoding="utf-8"
    )
    for name, source in modules.items():
        (root / "autobot-backend" / "api" / f"{name}.py").write_text(source, encoding="utf-8")
    scanner = scanner_mod.BackendEndpointScanner(project_root=root)
    return {(ep.method, ep.path) for ep in scanner.scan_all_endpoints()}


@pytest.mark.parametrize(("include", "path"), [("", "/api/reg/x/a"), (', prefix="/y"', "/api/reg/x/y/a")])
def test_a_router_included_in_the_same_file_keeps_its_parent_prefix(tmp_path, include, path):
    source = (
        'router = APIRouter(prefix="/x")\nsub = APIRouter()\n\n'
        f'@sub.get("/a")\nasync def read(): ...\n\nrouter.include_router(sub{include})\n'
    )

    assert _scan(tmp_path, hub=source) == {("GET", path)}


def test_a_router_mounted_twice_is_listed_at_both_paths(tmp_path):
    found = _scan(
        tmp_path,
        hub=(
            "from api.child import router as child_router\nrouter = APIRouter()\n"
            'router.include_router(child_router, prefix="/one")\n'
            'router.include_router(child_router, prefix="/two")\n'
        ),
        child='router = APIRouter()\n@router.get("/a")\nasync def read(): ...\n',
    )

    assert found == {("GET", "/api/reg/one/a"), ("GET", "/api/reg/two/a")}


def test_a_registry_file_that_cannot_be_read_does_not_end_the_scan(tmp_path):
    registry = tmp_path / "autobot-backend" / "initialization" / "router_registry"
    registry.mkdir(parents=True)
    (registry / "gone_routers.py").symlink_to(tmp_path / "no_such_file.py")

    found = _scan(tmp_path, hub='router = APIRouter()\n@router.get("/a")\nasync def read(): ...\n')

    assert found == {("GET", "/api/reg/a")}


def test_the_cross_language_reader_takes_the_decorator_routers_prefix(tmp_path):
    module = tmp_path / "things.py"
    module.write_text(
        'admin_router = APIRouter(prefix="/admin")\nrouter = APIRouter()\n\n@router.post("")\nasync def c(): ...\n',
        encoding="utf-8",
    )

    found = PythonPatternExtractor().extract_patterns(module)

    assert [(p["method"], p["path"]) for p in found if "method" in p] == [("POST", "/")]
