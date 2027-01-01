# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Copyright (c) 2025 mrveiss
# Author: mrveiss
"""Every ``@router.websocket`` route must upgrade through the nginx proxy (#13604).

A WebSocket-only route reached over plain HTTP gets a 404 from Starlette, because
there is no HTTP handler on it.  So when nginx forwards the handshake without the
``Upgrade``/``Connection`` headers, the browser sees ``404`` and blames the
backend — while the route itself is perfectly fine and answers ``101`` when
called directly.

That shipped three times (#1144, #1460, #13604).  Each was closed by appending
one more ``location`` block to a hand-maintained allowlist, so the next route
added broke exactly the same way.  These tests encode the invariant the allowlist
was standing in for: *the block nginx actually selects for a WebSocket path sets
the upgrade headers*, whichever block that turns out to be.

The Docker configs (#24442) are plain nginx files that share blocks through
``include``; those are resolved before the same parser reads them.

The tests are static — they read the templates, the Docker configs and the route decorators.
No nginx and no running backend is involved, so they hold in CI.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._infra_backend_names import tracked_py
from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_text

REPO_ROOT = repo_root()
BACKEND = REPO_ROOT / "autobot-backend"
REGISTRY_DIR = BACKEND / "initialization" / "router_registry"

# app_factory.py mounts every registry router as f"/api{prefix}" -- both
# `include_router` calls do. (Was cited as `:77`, which is a docstring quote.)
API_MOUNT = "/api"

TEMPLATES = (
    "autobot-slm-backend/ansible/roles/frontend/templates/nginx-frontend.conf.j2",
    "autobot-slm-backend/ansible/roles/backend/templates/nginx-backend.conf.j2",
    "autobot-slm-backend/ansible/roles/slm_manager/templates/autobot-slm.conf.j2",
)

# The blocks a request falls through to when nothing more specific matches.  If
# these upgrade, a new WebSocket route works without touching nginx at all —
# which is the entire point of #13604.
CATCH_ALL_PREFIXES = ("/api/", "/slm/api/", "/")

DOCKER_DIR = "docker/nginx"
# Each Docker top-level config and the general API locations it must serve.
DOCKER_GENERAL = {
    "nginx.conf": ("/api/", "/slm/api/"),
    "nginx-ssl.conf": ("/api/", "/slm/api/"),
    "nginx-slm.conf": ("/slm/api/",),
    "nginx-slm-ssl.conf": ("/slm/api/",),
}
DOCKER_FULL_STACK = tuple(name for name, prefixes in DOCKER_GENERAL.items() if "/api/" in prefixes)
# Included from outside docker/nginx: nginx's own types and the one-line upload cap.
EXTERNAL_INCLUDES = ("mime.types", "upload-cap.conf")
VOICE_SOCKET = "/api/voice/stream"

# What a location must declare to pass a WebSocket handshake on.
MAPPED_CONNECTION = r"\$connection_upgrade"
ANY_CONNECTION = r'(?:\$connection_upgrade|"upgrade")'


def _declares_upgrade(body: str) -> bool:
    return "proxy_set_header Upgrade" in re.sub(r"[ \t]+", " ", body)


class Location:
    """One nginx ``location`` block, reduced to what matching needs.

    *server_sets_upgrade* is the enclosing ``server`` block's answer.  It
    matters because ``proxy_set_header`` is **replace, not merge**: a location
    that declares any ``proxy_set_header`` of its own discards every inherited
    one, and a location that declares none inherits the whole server-level set.
    Modelling that is the difference between reading this config correctly and
    flagging a working ``location /`` that inherits the headers from above.
    """

    def __init__(self, modifier: str, pattern: str, body: str, server_sets_upgrade: bool) -> None:
        self.modifier = modifier
        self.pattern = pattern
        self.body = body
        self.server_sets_upgrade = server_sets_upgrade

    @property
    def proxies(self) -> bool:
        return "proxy_pass" in self.body

    @property
    def sets_upgrade(self) -> bool:
        if "proxy_set_header" in self.body:
            return _declares_upgrade(self.body)
        return self.server_sets_upgrade

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"location {self.modifier} {self.pattern}".replace("  ", " ")


class SlashRedirect(Location):
    """nginx's own 301 from a path to a proxied ``location <path>/``: no handshake gets past it."""

    proxies = True

    def __init__(self, pattern: str) -> None:
        super().__init__("301 to", pattern, "", False)


def _strip_jinja(text: str) -> str:
    """Drop Jinja markers, keeping the nginx structure they wrap.

    ``{% if %}``/``{% endif %}`` lines are removed rather than evaluated: a
    conditional block still declares real directives, and for matching purposes
    the conditional arms are all reachable on some host.
    """
    text = re.sub(r"\{%.*?%\}", "", text, flags=re.DOTALL)
    return re.sub(r"\{\{.*?\}\}", "X", text, flags=re.DOTALL)


def _block_end(text: str, start: int) -> int:
    """Index just past the ``}`` closing the block opened before *start*."""
    depth, i = 1, start
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return i


def _parse_locations(text: str) -> list[Location]:
    """Extract every ``location`` block, tagged with its server's header state.

    Locations are collected per ``server`` block so each one knows whether the
    server above it sets the upgrade headers.
    """
    out: list[Location] = []
    for server in re.finditer(r"\bserver\s*\{", text):
        body = text[server.end() : _block_end(text, server.end()) - 1]
        out.extend(_locations_in(body, _declares_upgrade(_server_level(body))))
    return out


def _server_level(body: str) -> str:
    """*body* without its location blocks, at whatever indentation they are written."""
    kept, done = [], 0
    for match in re.finditer(r"location\s+[=~^*]*\s*[^\s{]+\s*\{", body):
        if match.start() >= done:
            kept.append(body[done : match.start()])
            done = _block_end(body, match.end())
    return "".join(kept) + body[done:]


def _locations_in(body: str, server_sets_upgrade: bool) -> list[Location]:
    """Every ``location`` block directly inside one server body."""
    found: list[Location] = []
    for match in re.finditer(r"location\s+([=~^*]*)\s*([^\s{]+)\s*\{", body):
        end = _block_end(body, match.end())
        found.append(
            Location(
                match.group(1).strip(),
                match.group(2),
                body[match.end() : end - 1],
                server_sets_upgrade,
            )
        )
    return found


def _select(locations: list[Location], path: str) -> Location | None:
    """Pick the block nginx would use for *path*, following its precedence.

    Exact ``=`` wins; then the 301 nginx sends for a proxied ``location <path>/`` when no location is
    *path* itself; then the longest ``^~`` prefix (which suppresses regex);
    then regexes in declaration order; then the longest plain prefix.
    """
    for loc in locations:
        if loc.modifier == "=" and loc.pattern == path:
            return loc
    plain = [loc for loc in locations if loc.modifier in ("", "^~")]
    if all(loc.pattern != path for loc in plain) and any(loc.pattern == f"{path}/" and loc.proxies for loc in plain):
        return SlashRedirect(f"{path}/")
    prefixes = [loc for loc in plain if path.startswith(loc.pattern)]
    best = max(prefixes, key=lambda loc: len(loc.pattern), default=None)
    if best is not None and best.modifier == "^~":
        return best
    for loc in locations:
        if loc.modifier.startswith("~") and re.search(loc.pattern, path):
            return loc
    return best


def _mounted_at(entry: ast.Tuple, imported: dict[str, str]) -> tuple[str, str] | None:
    """(module, prefix) of a registry entry, in any of its forms: the module's name or the imported router first,
    and the prefix after it or after the router's attribute name. Empty is a prefix too."""
    head, *rest = entry.elts
    module = imported.get(head.id) if isinstance(head, ast.Name) else getattr(head, "value", None)
    texts = [e.value for e in rest[:2] if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    prefix = next((text for text in texts if not text or text.startswith("/")), None)
    return (module, prefix) if isinstance(module, str) and prefix is not None else None


def _registry_prefixes() -> dict[str, str]:
    """Map ``api.<module>`` -> mount prefix from the router registry tuples (#24486: every form of them)."""
    prefixes: dict[str, str] = {}
    for path in sorted(REGISTRY_DIR.glob("*.py")):
        nodes = list(ast.walk(parse_cache.parse(path.read_text(encoding="utf-8"))))
        imports = [node for node in nodes if isinstance(node, ast.ImportFrom)]
        imported = {a.asname or a.name: node.module for node in imports for a in node.names if a.name == "router"}
        for node in nodes:
            if isinstance(node, ast.Tuple) and len(node.elts) >= 4 and (mounted := _mounted_at(node, imported)):
                prefixes.setdefault(*mounted)
    return prefixes


def _own_prefix(source: Path) -> str:
    """The prefix ``router = APIRouter(prefix=...)`` gives every route of *source*; empty when it gives none."""
    for node in parse_cache.parse(source.read_text(encoding="utf-8")).body:
        named = isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "router"
        if named and isinstance(node.value, ast.Call):
            return next((ast.literal_eval(k.value) for k in node.value.keywords if k.arg == "prefix"), "")
    return ""


def _websocket_routes() -> list[tuple[str, str]]:
    """Return ``(source_ref, full_path)`` for every ``@router.websocket`` route."""
    prefixes = _registry_prefixes()
    routes: list[tuple[str, str]] = []
    for module, prefix in sorted(prefixes.items()):
        source = BACKEND / (module.replace(".", "/") + ".py")
        if not source.exists():
            continue
        for lineno, sub in _websocket_decorators(source):
            full = f"{API_MOUNT}{prefix}{_own_prefix(source)}{sub}".replace("//", "/")
            routes.append((f"{source.relative_to(REPO_ROOT)}:{lineno}", full))
    return routes


def _websocket_decorators(source: Path) -> list[tuple[int, str]]:
    """Every ``@router.websocket("<path>")`` in *source*, as (lineno, path)."""
    found: list[tuple[int, str]] = []
    for match in re.finditer(r"@router\.websocket\(\s*[\"']([^\"']+)[\"']", source.read_text(encoding="utf-8")):
        lineno = source.read_text(encoding="utf-8")[: match.start()].count("\n") + 1
        found.append((lineno, match.group(1)))
    return found


def _closed_routes(locations: list[Location]) -> list[str]:
    """The WebSocket routes that one of *locations* serves without passing the handshake on."""
    chosen = [(ref, path, _select(locations, path)) for ref, path in _websocket_routes()]
    served = [(ref, path, loc) for ref, path, loc in chosen if loc is not None and loc.proxies]
    return [f"{path} -> {loc!r} (declared at {ref})" for ref, path, loc in served if not loc.sets_upgrade]


def _locations_for(template: str) -> list[Location]:
    path = REPO_ROOT / template
    if not path.exists():  # pragma: no cover - template moved
        pytest.skip(f"{template} not found")
    return _parse_locations(_strip_jinja(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("template", TEMPLATES)
def test_catch_all_proxy_blocks_set_the_upgrade_headers(template: str) -> None:
    """The fall-through blocks must upgrade, so a NEW route needs no nginx edit.

    This is the regression test for the recurring class.  Adding a WebSocket
    route to the backend must not require anyone to remember to add a location
    block; if this passes, forgetting is harmless.
    """
    locations = _locations_for(template)
    catch_alls = [loc for loc in locations if loc.modifier == "" and loc.pattern in CATCH_ALL_PREFIXES and loc.proxies]
    assert catch_alls, f"{template}: no catch-all proxy block found to check"
    missing = [repr(loc) for loc in catch_alls if not loc.sets_upgrade]
    assert not missing, (
        f"{template}: these fall-through blocks do not set 'proxy_set_header Upgrade', "
        f"so any WebSocket route landing in them reaches the backend as a plain GET "
        f"and is answered 404: {missing}"
    )


@pytest.mark.parametrize("template", TEMPLATES)
def test_every_websocket_route_lands_in_an_upgrading_block(template: str) -> None:
    """For each real WS route, the block nginx selects must set the headers.

    Catches the subtler variant of the bug: a regex location beats every prefix
    location, so a route can be shadowed by a block that was never meant to
    handle WebSockets at all.
    """
    assert _websocket_routes(), "no @router.websocket routes discovered — the parser is broken"
    broken = _closed_routes(_locations_for(template))
    assert not broken, (
        f"{template}: these WebSocket routes resolve to a block that strips the "
        f"upgrade, so their handshake returns 404: {broken}"
    )


def test_the_route_parser_finds_the_route_from_the_original_report() -> None:
    """Guard the parser itself: #13604 was reported against /api/quality/ws."""
    paths = {path for _, path in _websocket_routes()}
    assert "/api/quality/ws" in paths, (
        "expected /api/quality/ws (api/analytics_quality.py, mounted at /quality) — "
        f"parser returned {len(paths)} routes"
    )


def test_every_module_with_a_websocket_route_is_read() -> None:
    """#24486: routers registered as objects, with an empty prefix or by attribute name were left out unnoticed."""
    prefixes, unread = _registry_prefixes(), []
    for rel in tracked_py(REPO_ROOT, BACKEND.name):
        source = REPO_ROOT / rel
        declared = len(re.findall(r"^@\w+\.websocket\(", source.read_text(encoding="utf-8"), re.MULTILINE))
        module = rel.removeprefix(f"{BACKEND.name}/").removesuffix(".py").replace("/", ".")
        if declared and not rel.endswith("_test.py"):
            if module not in prefixes or len(_websocket_decorators(source)) != declared:
                unread.append(rel)
    assert not unread, f"the guard does not know where these WebSocket routes are mounted: {unread}"


@pytest.mark.parametrize(
    "path", [VOICE_SOCKET, "/api/ws", "/api/monitoring/realtime", "/api/workspace/tasks/{task_id}/shell"]
)
def test_a_route_of_each_registered_form_is_found(path: str) -> None:
    assert path in {found for _, found in _websocket_routes()}


def test_contrast_a_location_that_closes_off_the_voice_socket_is_reported() -> None:
    def _server(voice_header: str) -> list[Location]:
        general = "location /api/ { proxy_pass http://b; proxy_set_header Upgrade $http_upgrade; }"
        voice = f"location {VOICE_SOCKET} {{ proxy_pass http://b; proxy_set_header {voice_header}; }}"
        return _parse_locations(f"server {{ {general} {voice} }}")

    assert _closed_routes(_server("Upgrade $http_upgrade")) == []
    closed = _closed_routes(_server("Host $host"))
    assert len(closed) == 1 and closed[0].startswith(f"{VOICE_SOCKET} -> ")


def _docker_file(name: str) -> str:
    text = (REPO_ROOT / DOCKER_DIR / name).read_text(encoding="utf-8")
    return code_text(text, name=name, strip_trailing=True)


def _expand(name: str, read=_docker_file) -> str:
    """*name* with every ``include /etc/nginx/...`` replaced by that file, as nginx reads it."""

    def _included(match: re.Match[str]) -> str:
        target = match.group(1)
        return "" if target in EXTERNAL_INCLUDES else _expand(target, read)

    return re.sub(r"include\s+/etc/nginx/([\w.-]+)\s*;", _included, read(name))


def _absent(loc: Location, connection: str) -> list[str]:
    """The handshake directives *loc* does not declare itself (no Docker server block sets any)."""
    wanted = {
        "proxy_http_version 1.1": r"proxy_http_version\s+1\.1\s*;",
        "Upgrade": r"proxy_set_header\s+Upgrade\s+\$http_upgrade\s*;",
        "Connection": rf"proxy_set_header\s+Connection\s+{connection}\s*;",
    }
    return [label for label, pattern in wanted.items() if not re.search(pattern, loc.body)]


def _general_gaps(text: str, prefixes: tuple[str, ...]) -> list[str]:
    """Why a general API location in *text* would not upgrade; empty when every one does."""
    general = [loc for loc in _parse_locations(text) if loc.modifier == "" and loc.proxies]
    gaps = [f"{p}: no general proxy location" for p in prefixes if p not in {loc.pattern for loc in general}]
    for loc in general:
        if loc.pattern in prefixes:
            gaps += [f"{loc.pattern}: {label}" for label in _absent(loc, MAPPED_CONNECTION)]
    return gaps


def _read_timeout(loc: Location | None) -> int:
    assert loc is not None, "no location serves the path"
    match = re.search(r"proxy_read_timeout\s+(\d+)s?\s*;", loc.body)
    assert match, f"{loc!r} sets no proxy_read_timeout in seconds"
    return int(match.group(1))


def test_every_docker_top_level_config_is_checked() -> None:
    names = [path.name for path in (REPO_ROOT / DOCKER_DIR).glob("*.conf")]
    tops = {name for name in names if re.search(r"^http\s*\{", _docker_file(name), re.MULTILINE)}
    assert tops == set(DOCKER_GENERAL)


@pytest.mark.parametrize("config", DOCKER_GENERAL)
def test_docker_general_api_locations_pass_the_handshake(config: str) -> None:
    gaps = _general_gaps(_expand(config), DOCKER_GENERAL[config])
    assert not gaps, f"{config}: a WebSocket route without a location of its own cannot be opened: {gaps}"


@pytest.mark.parametrize("config", DOCKER_GENERAL)
def test_docker_defines_the_connection_map_once_at_http_level(config: str) -> None:
    text = _expand(config)
    maps = list(re.finditer(r"map\s+\$http_upgrade\s+\$connection_upgrade\s*\{([^}]*)\}", text))
    assert len(maps) == 1 and len(re.findall(r"\$connection_upgrade\s*\{", text)) == 1
    assert re.search(r"default\s+upgrade;", maps[0].group(1)) and re.search(r"''\s+close;", maps[0].group(1))
    assert maps[0].end() < re.search(r"\bserver\s*\{", text).start()


@pytest.mark.parametrize("config", DOCKER_FULL_STACK)
def test_every_websocket_route_can_be_opened_through_docker(config: str) -> None:
    locations = _parse_locations(_expand(config))
    routes = _websocket_routes()
    assert routes, "no @router.websocket routes discovered — the parser is broken"
    broken = []
    for ref, path in routes:
        chosen = _select(locations, path)
        if chosen is None or not chosen.proxies or _absent(chosen, ANY_CONNECTION):
            broken.append(f"{path} -> {chosen!r} (declared at {ref})")
    assert not broken, f"{config}: these WebSocket routes cannot be opened: {broken}"


@pytest.mark.parametrize("config", DOCKER_FULL_STACK)
def test_docker_upgrades_the_socket_at_the_bare_api_ws_path(config: str) -> None:
    # Named here: without an exact location, nginx answers this path with a 301 to /api/ws/.
    assert '@router.websocket("/ws")' in (BACKEND / "api" / "websockets.py").read_text(encoding="utf-8")
    chosen = _select(_parse_locations(_expand(config)), "/api/ws")
    assert chosen.proxies and not _absent(chosen, ANY_CONNECTION), f"{config}: /api/ws -> {chosen!r}"


@pytest.mark.parametrize("config", DOCKER_FULL_STACK)
def test_docker_keeps_a_quiet_voice_socket_as_long_as_the_fleet_does(config: str) -> None:
    fleet = _read_timeout(_select(_locations_for(TEMPLATES[0]), VOICE_SOCKET))
    assert _read_timeout(_select(_parse_locations(_expand(config)), VOICE_SOCKET)) == fleet


_PLANTED_ROUTES = """location /api/ {
    proxy_pass http://backend/api/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
}
"""


def _planted_gaps(routes: str) -> list[str]:
    files = {"top.conf": "server {\n    include /etc/nginx/routes.conf;\n}\n", "routes.conf": routes}
    return _general_gaps(_expand("top.conf", files.__getitem__), ("/api/",))


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("    proxy_http_version 1.1;\n", "proxy_http_version 1.1"),
        ("    proxy_set_header Upgrade $http_upgrade;\n", "Upgrade"),
        ("    proxy_set_header Connection $connection_upgrade;\n", "Connection"),
    ],
)
def test_contrast_a_planted_location_without_a_directive_is_reported(line: str, label: str) -> None:
    assert _planted_gaps(_PLANTED_ROUTES) == []
    assert _planted_gaps(_PLANTED_ROUTES.replace(line, "")) == [f"/api/: {label}"]


def test_contrast_no_general_location_is_a_failure_not_a_pass() -> None:
    assert _planted_gaps("location /ws {\n    proxy_pass http://backend/ws;\n}\n") == [
        "/api/: no general proxy location"
    ]


def test_contrast_a_socket_at_a_slash_locations_bare_path_is_redirected_not_upgraded() -> None:
    slashed = _PLANTED_ROUTES.replace("location /api/ {", "location /api/ws/ {")
    old = _select(_parse_locations(f"server {{\n{_PLANTED_ROUTES}{slashed}}}\n"), "/api/ws")
    assert isinstance(old, SlashRedirect) and old.proxies and _absent(old, ANY_CONNECTION)

    exact = _PLANTED_ROUTES.replace("location /api/ {", "location = /api/ws {")
    fixed = _select(_parse_locations(f"server {{\n{_PLANTED_ROUTES}{slashed}{exact}}}\n"), "/api/ws")
    assert fixed.modifier == "=" and not _absent(fixed, ANY_CONNECTION)
