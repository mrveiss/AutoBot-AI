# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A route declared with the empty path is served at its router's prefix (#12745).

``@router.post("")`` was dropped by both readers, so every call to such a route
was reported as targeting a missing endpoint.
"""

from pathlib import Path

import pytest

from api.codebase_analytics import api_endpoint_scanner as scanner_mod
from api.codebase_analytics.frontend_call_parser import parse_frontend_calls
from autobot_shared.paths import git_repo_root
from code_intelligence.cross_language_patterns.extractors import PythonPatternExtractor

_ROUTES = """router = APIRouter(prefix="/things")

@router.post("")
async def create(): ...

@router.get("")
async def read(): ...
"""

#: Makes ``ast.parse`` fail, so the scanner takes its regex reader.
_UNPARSEABLE = "\ndef broken(:\n"


def _scan(root: Path, source: str, registry_prefix: str = "/reg") -> list:
    """Endpoints of ``api/things.py``, mounted by a registry at *registry_prefix*."""
    backend = root / "autobot-backend"
    (backend / "api").mkdir(parents=True)
    registry = backend / "initialization" / "router_registry"
    registry.mkdir(parents=True)
    (registry / "core_routers.py").write_text(
        "from api.things import router as things_router\n"
        f'ROUTERS = [(things_router, "{registry_prefix}", ["t"], "things")]\n',
        encoding="utf-8",
    )
    module = backend / "api" / "things.py"
    module.write_text(source, encoding="utf-8")
    scanner = scanner_mod.BackendEndpointScanner(project_root=root)
    scanner._collect_router_prefixes()
    return scanner._scan_file(module)


def _served(endpoints: list) -> set:
    return {(ep.method, ep.path) for ep in endpoints}


@pytest.mark.parametrize("tail", ["", _UNPARSEABLE], ids=["syntax_tree", "regex_fallback"])
@pytest.mark.parametrize("registry_prefix", ["/reg", ""], ids=["registry_prefix", "no_registry_prefix"])
def test_empty_path_is_served_at_the_composed_prefixes(tmp_path, tail, registry_prefix):
    found = _served(_scan(tmp_path, _ROUTES + tail, registry_prefix))

    path = f"/api{registry_prefix}/things"
    assert found == {("POST", path), ("GET", path)}


@pytest.mark.parametrize("argument", ["BASE_PATH", "", "None"], ids=["variable", "no_argument", "not_a_string"])
@pytest.mark.parametrize("tail", ["", _UNPARSEABLE], ids=["syntax_tree", "regex_fallback"])
def test_a_path_that_cannot_be_read_is_no_route(tmp_path, argument, tail):
    source = f"router = APIRouter()\n\n@router.get({argument})\nasync def read(): ...\n"

    assert _scan(tmp_path, source + tail) == []


def test_each_router_of_a_file_keeps_its_own_prefix(tmp_path):
    source = (
        'router = APIRouter(prefix="/agents")\n'
        'runs_router = APIRouter(prefix="/heartbeat-runs")\n'
        "plain_router = APIRouter()\n\n"
        '@router.get("")\nasync def agents(): ...\n\n'
        '@runs_router.get("")\nasync def runs(): ...\n\n'
        '@plain_router.get("/plain")\nasync def plain(): ...\n'
    )

    assert _served(_scan(tmp_path, source, "")) == {
        ("GET", "/api/agents"),
        ("GET", "/api/heartbeat-runs"),
        ("GET", "/api/plain"),
    }


def test_a_prefix_that_only_starts_with_api_keeps_the_registry_prefix(tmp_path):
    source = 'router = APIRouter(prefix="/api-keys")\n\n@router.get("")\nasync def read(): ...\n'

    assert _served(_scan(tmp_path, source)) == {("GET", "/api/reg/api-keys")}


def test_calls_to_the_prefix_leave_nothing_missing(tmp_path):
    endpoints = _scan(tmp_path, _ROUTES, "")
    calls = parse_frontend_calls(
        "await apiClient.post('/api/things', form)\nawait apiClient.get<Thing[]>('/api/things')\n",
        "src/x.ts",
    )

    analysis = scanner_mod.EndpointMatcher(endpoints, calls).analyze()

    assert [call.method for call in calls] == ["POST", "GET"]
    assert analysis.missing == []
    assert analysis.low_confidence == []
    assert analysis.used_endpoints == 2


def _real_scanner() -> scanner_mod.BackendEndpointScanner:
    """The scanner on this checkout, with its real router registry read."""
    scanner = scanner_mod.BackendEndpointScanner(git_repo_root(Path(__file__).resolve().parent).resolve())
    scanner._collect_router_prefixes()
    return scanner


def test_the_theme_calls_of_the_real_frontend_find_their_routes():
    scanner = _real_scanner()
    endpoints = scanner._scan_file(scanner.backend_dir / "api" / "themes.py")
    frontend = scanner_mod.FrontendAPICallScanner(scanner.project_root)
    calls = [
        call
        for name in ("views/slm/ThemeManagerView.vue", "composables/useThemeRegistry.ts")
        for call in frontend._scan_file(frontend.frontend_path / name)
    ]

    analysis = scanner_mod.EndpointMatcher(endpoints, calls).analyze()

    assert {("GET", "/api/themes"), ("POST", "/api/themes")} <= _served(endpoints)
    assert {("GET", "/api/themes"), ("POST", "/api/themes")} <= {(call.method, call.path) for call in calls}
    assert not [item for item in analysis.missing + analysis.low_confidence if item.path == "/api/themes"]


@pytest.mark.parametrize(
    ("module", "method", "path"),
    [
        ("adapters", "GET", "/api/llc/adapters"),
        ("agents", "GET", "/api/llc/agents"),
        ("boards", "GET", "/api/llc/boards"),
        ("goals", "GET", "/api/llc/goals"),
        ("runs", "GET", "/api/llc/heartbeat-runs"),
        ("work_items", "GET", "/api/llc/work-items"),
        ("work_items", "POST", "/api/llc/work-items"),
    ],
)
def test_the_company_os_collection_routes_are_found(module, method, path):
    scanner = _real_scanner()

    found = _served(scanner._scan_file(scanner.backend_dir / "llc" / "api" / f"{module}.py"))

    assert (method, path) in found


@pytest.mark.parametrize(("prefix", "path"), [('prefix="/things"', "/things"), ("", "/")])
def test_the_cross_language_reader_lists_an_empty_path(tmp_path, prefix, path):
    module = tmp_path / "things.py"
    module.write_text(f'router = APIRouter({prefix})\n\n@router.post("")\nasync def create(): ...\n', encoding="utf-8")

    found = PythonPatternExtractor().extract_patterns(module)

    assert [(p["method"], p["path"]) for p in found if "method" in p] == [("POST", path)]


#: registry -> ``hub`` -> ``mid`` (``from api import x`` + ``x.router``) -> ``leaf`` (``import router as``).
_CHAIN = {
    "hub": 'from api import mid\nrouter = APIRouter(prefix="/hub")\nrouter.include_router(mid.router)\n',
    "mid": (
        "from api.leaf import router as leaf_router\n"
        'router = APIRouter(prefix="/mid")\n'
        "router.include_router(leaf_router)\n"
        '@router.get("")\nasync def read(): ...\n'
    ),
    "leaf": 'router = APIRouter(prefix="/leaf")\n@router.get("/{leaf_id}")\nasync def read(leaf_id): ...\n',
}


@pytest.mark.parametrize("reverse", [False, True], ids=["parent_read_first", "child_read_first"])
def test_a_nested_router_carries_every_parent_prefix_in_any_reading_order(tmp_path, monkeypatch, reverse):
    backend = tmp_path / "autobot-backend"
    registry = backend / "initialization" / "router_registry"
    registry.mkdir(parents=True)
    (backend / "api").mkdir()
    for name, source in _CHAIN.items():
        (backend / "api" / f"{name}.py").write_text(source, encoding="utf-8")
    (registry / "core_routers.py").write_text(
        'from api.hub import router as hub_router\nROUTERS = [(hub_router, "/reg", ["t"], "hub")]\n', encoding="utf-8"
    )
    real_rglob = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: sorted(real_rglob(self, pattern), reverse=reverse))

    endpoints = scanner_mod.BackendEndpointScanner(project_root=tmp_path).scan_all_endpoints()

    assert _served(endpoints) == {("GET", "/api/reg/hub/mid"), ("GET", "/api/reg/hub/mid/leaf/{leaf_id}")}


@pytest.mark.parametrize(
    ("file", "path"),
    [
        ("api/user_management/teams.py", "/api/user-management/teams"),
        ("api/user_management/users.py", "/api/user-management/users"),
        ("api/user_management/organizations.py", "/api/user-management/organizations"),
        ("api/knowledge_chroma_empty.py", "/api/knowledge/chroma/empty-collections"),
        ("api/knowledge_code_graph_cleanup.py", "/api/knowledge/chroma/code-graph-unscoped"),
        ("api/settings_env_copies.py", "/api/settings/env-secret-copies"),
    ],
)
def test_the_real_nested_routes_are_served_under_their_parents(file, path):
    scanner = _real_scanner()

    found = _served(scanner._scan_file(scanner.backend_dir / file))

    assert ("GET", path) in found
