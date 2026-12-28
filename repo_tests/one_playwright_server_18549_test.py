# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One `playwright-server.js` (#18549).

The browser worker existed in three copies (`autobot-browser-worker/`, an infrastructure
scripts copy and a tests copy) that had drifted apart: only the first carried per-session
contexts and the `/automation` dispatcher. Every systemd unit, compose file and setup
script now runs or copies `autobot-browser-worker/playwright-server.js`; a second tracked
file of that name is the fork returning.

The detector is a basename comparison over the tracked JavaScript of every tree that has
ever held a copy, so a copy renamed into a new directory is still caught while a doc that
merely names the file is not.

A second server also arrives without a file: a command that starts Playwright's own protocol
server, or a ready-made browser-server image (#19431). Every deployment file is read for
those. A server of our own under a name with no `browser`/`playwright` and `server` in it, and
not mounted as `/app/server.js`, is not seen.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._comment_syntax import code_text
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_CANONICAL = "autobot-browser-worker/playwright-server.js"
_NAME = "playwright-server.js"
_ROOTS = ("autobot-browser-worker", "autobot-infrastructure", "autobot-frontend")


def _copies(paths: list[str]) -> list[str]:
    """Paths whose file name is the server's, whichever directory holds them."""
    return [rel for rel in paths if rel.rsplit("/", 1)[-1] == _NAME]


def _javascript_population(root: Path) -> list[str]:
    """Tracked `.js` under the roots. An empty enumeration is REACH's to refuse, not an exception."""
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(".js")]


REACH = declare(
    "one-playwright-server-scan",
    discover=_javascript_population,
    what="tracked javascript",
    roots=_ROOTS,
    growth=40,
)


@pytest.mark.parametrize(
    ("label", "paths", "expected"),
    [
        ("the canonical alone", [_CANONICAL, "autobot-browser-worker/session-store.js"], [_CANONICAL]),
        (
            "a deliberately added copy",
            [_CANONICAL, "autobot-infrastructure/shared/scripts/infrastructure/playwright-server.js"],
            [_CANONICAL, "autobot-infrastructure/shared/scripts/infrastructure/playwright-server.js"],
        ),
        ("a similarly named file", ["autobot-infrastructure/shared/tests/playwright-server.test.js"], []),
        ("a different name", ["autobot-frontend/server.js"], []),
    ],
)
def test_the_matcher_finds_a_copy_by_name_and_nothing_else(label: str, paths: list[str], expected: list[str]) -> None:
    assert _copies(paths) == expected, label


def test_the_scan_is_not_vacuous() -> None:
    assert _CANONICAL in REACH.examined(repo_root()), "the canonical copy must be in the scanned population"


def test_exactly_one_tracked_playwright_server() -> None:
    copies = _copies(REACH.examined(repo_root()))
    assert copies == [_CANONICAL], (
        f"#18549: tracked playwright-server.js files: {copies}; the only one is {_CANONICAL}. "
        "Point the unit, compose file or script at it instead of copying it."
    )


_COMPOSE_DIR = "autobot-infrastructure/shared/docker/compose"
_MOUNTERS = ("docker-compose.playwright.yml", "docker-compose.playwright-vnc.yml")


def _port_mismatch(text: str) -> str | None:
    """Why a compose file that mounts the canonical server would listen on the wrong port, or None.

    The canonical server listens on ``PLAYWRIGHT_PORT`` (default 9001); the compose
    healthchecks probe ``localhost:<port>/health``. Both must name the same port.
    """
    if _CANONICAL not in text:
        return None
    env = re.search(r"PLAYWRIGHT_PORT=(?:\$\{\w+:-)?(\d+)", text)
    health = re.search(r"localhost:(?:\$\{\w+:-)?(\d+)\}?/health", text)
    if env is None:
        return "mounts the canonical server but does not set PLAYWRIGHT_PORT"
    if health is not None and health.group(1) != env.group(1):
        return f"PLAYWRIGHT_PORT={env.group(1)} but the healthcheck probes {health.group(1)}"
    return None


@pytest.mark.parametrize("name", _MOUNTERS)
def test_compose_sets_the_port_its_healthcheck_probes(name):
    text = (repo_root() / _COMPOSE_DIR / name).read_text(encoding="utf-8")
    assert _CANONICAL in text, f"{name} no longer mounts the canonical server; update _MOUNTERS"
    assert _port_mismatch(text) is None, f"{name}: {_port_mismatch(text)}"


def test_port_matcher_contrast():
    mounted = f"- ../{_CANONICAL}:/app/server.js\n"
    probe = 'test: ["CMD", "curl", "-f", "http://localhost:3000/health"]\n'
    assert _port_mismatch(mounted + probe) == "mounts the canonical server but does not set PLAYWRIGHT_PORT"
    assert "probes 3000" in _port_mismatch(mounted + "- PLAYWRIGHT_PORT=9001\n" + probe)
    assert _port_mismatch(mounted + "- PLAYWRIGHT_PORT=3000\n" + probe) is None
    assert _port_mismatch(probe) is None
    # The compose files spell both sides as `${NAME:-N}` fallbacks (#19418).
    fallback = "- PLAYWRIGHT_PORT=${PORT:-9001}\n"
    assert _port_mismatch(mounted + fallback + probe.replace(":3000/", ":${PORT:-9001}/")) is None
    assert "probes 3000" in _port_mismatch(mounted + fallback + probe.replace(":3000/", ":${PORT:-3000}/"))


_DEPLOY_TREES = ("autobot-slm-backend", "autobot-infrastructure", "autobot-browser-worker")
_DEPLOY_ROOTS = (*_DEPLOY_TREES, "docker/", "docker-compose", "run_agent.sh")
_DEPLOY_PATHSPECS = (*_DEPLOY_TREES, "docker/", "docker-compose*.yml", "run_agent.sh")
_DEPLOY_SUFFIXES = (".yml", ".yaml", ".sh", ".j2", ".service", ".py", ".js", ".ts", "package.json")
_HYBRID = "autobot-slm-backend/ansible/playbooks/deploy-hybrid-docker.yml"

#: Each names a browser server. The separator class spans exec arrays, YAML lists and `\` continuations.
_OTHER_SERVERS = (
    re.compile(r"""\bplaywright(?:-core)?(?:@[\w.^~-]+)?(?:/cli\.js)?[\s,"'\[\]\\-]+(?:run|launch)-server\b"""),
    re.compile(r"\blaunchServer\s*\("),
    re.compile(r"\b(?:browserless/[\w-]+|selenium/(?:standalone|hub|node)[\w-]*)"),
)
#: A script run by node, or mounted as the container's server, that must be the canonical one.
_SERVER_SCRIPTS = (
    re.compile(r"""\bnode\s+([^\s"';|&]*(?:browser|playwright)[^\s"';|&/]*server\.js)"""),
    re.compile(r"""([^\s"':]+\.js):/app/server\.js"""),
)


def _other_servers(text: str, name: str) -> list[str]:
    """What the file *name* starts as a browser server other than the canonical one; whole-line comments are not read."""
    code = code_text(text, name=name)
    found = [match.group(0) for pattern in _OTHER_SERVERS for match in pattern.finditer(code)]
    scripts = (script for pattern in _SERVER_SCRIPTS for script in pattern.findall(code))
    return found + [script for script in scripts if script.rsplit("/", 1)[-1] != _NAME]


def _deployment_files(root: Path) -> list[str]:
    """Tracked non-test files that can start a server. An empty enumeration is REACH's to refuse."""
    try:
        tracked = tracked_paths(root, *_DEPLOY_PATHSPECS)
    except EmptyEnumeration:
        return []
    return [
        rel
        for rel in tracked
        if (rel.endswith(_DEPLOY_SUFFIXES) or "Dockerfile" in rel)
        and "tests" not in rel.split("/")[:-1]
        and not is_test_filename(rel.rsplit("/", 1)[-1])
    ]


LAUNCH_REACH = declare(
    "one-browser-server-launch-scan",
    discover=_deployment_files,
    what="deployment files",
    roots=_DEPLOY_ROOTS,
    floor=1259,  # mid-window: population 1359, window (1159, 1359); pins until it lands (#19676)
    growth=200,
)


@pytest.mark.parametrize(
    ("label", "name", "text"),
    [
        (
            "the hybrid playbook's old command",
            "deploy.yml",
            'command: >\n  sh -c "Xvfb :99 &\n  npx playwright run-server --port {{ playwright_port }} --host 0.0.0.0"',
        ),
        ("an exec array", "Dockerfile", 'CMD ["npx", "playwright", "run-server"]'),
        ("a YAML list", "compose.yml", "command:\n  - npx\n  - playwright\n  - launch-server"),
        ("a pinned package", "browser.service", "ExecStart=/usr/bin/npx playwright@1.0.0 run-server"),
        ("a script's own server", "server.js", "const server = await chromium.launchServer({ port });"),
        ("a ready-made image", "compose.yml", "image: browserless/chrome:latest"),
        ("a second server script", "browser.service.j2", "ExecStart=/usr/bin/node /srv/browser-server.js"),
        ("another file mounted as the server", "compose.yml", "- ./other.js:/app/server.js"),
    ],
)
def test_another_browser_server_is_found(label: str, name: str, text: str) -> None:
    assert _other_servers(text, name), label


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("run_agent.sh", "exec node playwright-server.js"),
        ("compose.yml", f"- ../{_CANONICAL}:/app/server.js"),
        ("deploy.yml", "# was: npx playwright run-server"),
        ("server.js", "// was: chromium.launchServer({ port })"),
        ("Dockerfile", "npx playwright install chromium"),
    ],
)
def test_the_canonical_server_is_not_a_finding(name: str, text: str) -> None:
    assert _other_servers(text, name) == []


def test_no_deployment_path_starts_another_browser_server() -> None:
    root = repo_root()
    names = LAUNCH_REACH.examined(root)
    found = {rel: _other_servers((root / rel).read_text(encoding="utf-8", errors="replace"), rel) for rel in names}
    LAUNCH_REACH.completed(names, root)
    offenders = {rel: hits for rel, hits in found.items() if hits}
    assert not offenders, f"#19431: these start a browser server other than {_CANONICAL}: {offenders}"


def test_the_hybrid_container_runs_the_canonical_server() -> None:
    """The mounts and image come from the compose path's own files, so there is no second list to drift."""
    text = (repo_root() / _HYBRID).read_text(encoding="utf-8")
    assert f"exec node {_NAME}" in text
    assert "autobot-infrastructure/autobot-browser-worker/manifest.yml" in text
    assert f"{_MOUNTERS[1]}') | from_yaml" in text
    assert "browser-egress-guard: {{ browser_guard_service | to_json }}" in text
