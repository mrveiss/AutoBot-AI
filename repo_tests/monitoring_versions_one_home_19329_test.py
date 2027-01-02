# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The monitoring and logging tool versions have ONE home, and every reader derives from it (#19329).

The home is ``autobot-slm-backend/ansible/roles/_shared/files/tool-images.yml``. Compose services
``extends`` it, Ansible role defaults look it up, CI reads it with ``sed``, and ``install-slm.sh`` through
``lib/tool-image-version.sh``.
It holds the versions decided on 2026-10-26 (#19329) and later (#19804).

Known exceptions, which name no version: ``autobot-slm-backend/ansible/playbooks/deploy-base.yml`` installs the
distribution's ``prometheus-node-exporter`` apt package, and ``install-slm.sh`` its ``prometheus`` package.

This guard fails when a version literal appears anywhere else in the compose, infrastructure and Ansible
trees, when a reader stops deriving (a literal or a fallback in its place), or when ``latest`` comes back.
"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path

import jinja2
import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._tracked import tracked_paths_under

_ROOT = repo_root()
_HOME = "autobot-slm-backend/ansible/roles/_shared/files/tool-images.yml"
_ROOTS = ("docker-compose.yml", "autobot-infrastructure", "autobot-slm-backend/ansible")
_SUFFIXES = (".yml", ".yaml", ".ini", ".sh")
#: Each shape that states a version. An image may carry a registry prefix, quotes, a digest or a
#: trailing comment; its tag is read whole (``${X:-10}`` or ``-ubuntu`` stays in and fails equality).
#: An untagged image, an unpinned ``apt-get install`` and ``latest`` read as ``latest``.
_SITE = re.compile(
    r"\$\{(?P<stool>PROMETHEUS|GRAFANA|NODE_EXPORTER|LOKI|PROMTAIL)_VERSION:[-=](?P<sv>[^}\s]+)\}"
    r"|(?P<etool>PROMETHEUS|GRAFANA|NODE_EXPORTER|LOKI|PROMTAIL)_VERSION\s*=\s*[\"']?(?P<ev>[^\s\"'#$][^\s\"'#]*)"
    r"|(?P<tool>prometheus|grafana|node[_-]exporter|loki|promtail)_version\s*[:=]\s*[\"']?(?P<v>[\w.{}\s|-]+?)[\"']?\s*(?:#.*)?$"
    r"|image:\s*[\"']?(?:[\w.-]+(?::\d+)?/)*"
    r"(?:prom(?:etheus)?/(?P<itool>prometheus|node-exporter)|grafana/(?P<gtool>grafana|loki|promtail)(?:-oss)?)"
    r"(?::v?(?P<iv>[^\s@\"'#]+))?(?:@\S+?)?[\"']?\s*(?:#.*)?$"
    r"|apt-get\s+install\b[^\n]*?\s[\"']?(?P<atool>prometheus|grafana)"
    r"(?:=(?P<av>[^\s\"'$][^\s\"']*))?[\"']?(?=\s|$)",
    re.MULTILINE,
)

_TOOLS = ("prometheus", "grafana", "node_exporter", "loki", "promtail")

#: Every file allowed to state a version, and how many statements it holds.
_PINNED = {
    **{(_HOME, tool): 1 for tool in _TOOLS},
    ("autobot-infrastructure/shared/scripts/install-slm.sh", "prometheus"): 1,
}

#: Each Ansible role default that reads a version from the home.
_ROLE_READERS = (
    ("monitoring", "prometheus"),
    ("monitoring", "grafana"),
    ("monitoring", "node_exporter"),
    ("slm_agent", "node_exporter"),
    ("centralized_logging", "loki"),
    ("centralized_logging", "promtail"),
)
#: Each compose service that takes its image from the home.
_LOKI_COMPOSE = "autobot-infrastructure/shared/config/logging/loki/docker-compose-loki.yml"
_COMPOSE_READERS = (
    ("docker-compose.yml", "autobot-prometheus", "prometheus"),
    ("docker-compose.yml", "autobot-grafana", "grafana"),
    (_LOKI_COMPOSE, "loki", "loki"),
    (_LOKI_COMPOSE, "grafana", "grafana"),
)
#: Each workflow whose ``promver`` step reads the Prometheus version from the home.
_WORKFLOW_READERS = (".github/workflows/ci.yml", ".github/workflows/scheduled-cold-cache-canary.yml")
_SCRIPTS = "autobot-infrastructure/shared/scripts"

#: A statement that may differ from the home, and the issue that owns it. install-slm.sh installs the
#: distribution's Prometheus package (no version to pin); whether that installer is still supported
#: is decided on #19262.
_KNOWN_EXCEPTIONS = {("autobot-infrastructure/shared/scripts/install-slm.sh", "prometheus", "latest"): "#19262"}


def _sources(root: Path) -> list[Path]:
    found = []
    for top in _ROOTS:
        base = root / top
        if base.is_file():
            found.append(base)
        elif base.is_dir():
            found += [p for p in tracked_paths_under(base) if p.suffix in _SUFFIXES]
    return found


REACH = declare(
    "monitoring-version-literals",
    discover=_sources,
    growth=50,  # ~9%: ordinary growth between repins must not turn an unrelated PR red
    what="compose, infrastructure and Ansible yml/yaml/ini/sh files",
    roots=_ROOTS,
)


def sites(text: str) -> list[tuple[str, str]]:
    """(tool, version) for each version statement in *text*; an untagged image reads as ``latest``."""
    found = []
    for m in _SITE.finditer(text):
        g = m.groupdict()
        tool = next(g[k] for k in ("stool", "etool", "tool", "itool", "gtool", "atool") if g[k]).lower()
        tool = tool.replace("-", "_")  # ``node-exporter`` is the image's spelling of the same tool
        found.append((tool, (g["sv"] or g["ev"] or g["v"] or g["iv"] or g["av"] or "latest").strip()))
    return found


def home() -> dict[str, str]:
    return dict(sites((_ROOT / _HOME).read_text(encoding="utf-8")))


def test_the_home_holds_the_decided_versions() -> None:
    assert home() == {
        "prometheus": "2.53.0",
        "grafana": "11.6.16",
        "node_exporter": "1.7.0",
        "loki": "2.9.2",
        "promtail": "2.9.2",
    }, "maintainer decisions 2026-10-26, #19804 (#19329)"


@pytest.mark.parametrize("role,tool", _ROLE_READERS)
def test_a_role_default_looks_its_version_up_in_the_home(role: str, tool: str) -> None:
    roles = _ROOT / "autobot-slm-backend/ansible/roles"
    value = yaml.safe_load((roles / role / "defaults/main.yml").read_text(encoding="utf-8"))[f"{tool}_version"]
    assert value == (
        "{{ (lookup('file', role_path ~ '/../_shared/files/tool-images.yml') | from_yaml)"
        f".services.{tool}.image.split(':')[-1].lstrip('v') }}}}"
    )
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["from_yaml"] = yaml.safe_load
    env.globals["lookup"] = lambda _plugin, path: Path(path).read_text(encoding="utf-8")
    assert env.from_string(value).render(role_path=str(roles / role)) == home()[tool]


@pytest.mark.parametrize("compose,service,tool", _COMPOSE_READERS)
def test_a_compose_service_extends_the_home(compose: str, service: str, tool: str) -> None:
    path = _ROOT / compose
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))["services"][service]
    assert "image" not in spec, f"{compose}: {service} states its own image (#19329)"
    assert spec["extends"]["service"] == tool
    assert (path.parent / spec["extends"]["file"]).resolve() == (_ROOT / _HOME).resolve()


@pytest.mark.parametrize("workflow", _WORKFLOW_READERS)
def test_a_workflow_step_gets_the_version_from_the_home(workflow: str) -> None:
    """The whole step is compared, so a literal or a fallback added to it fails too."""
    jobs = yaml.safe_load((_ROOT / workflow).read_text(encoding="utf-8"))["jobs"].values()
    steps = [step for job in jobs for step in job.get("steps", []) if step.get("id") == "promver"]
    assert steps, f"{workflow}: no step resolves the Prometheus version (#19329)"
    for step in steps:
        lines = step["run"].strip().splitlines()
        read = re.fullmatch(r"V=\$\(sed -nE '([^']+)' (\S+)\)", lines[1])
        assert read and read[2] == _HOME, f"{workflow}: the version is not read from the home (#19329)"
        assert [lines[0], *lines[2:]] == [
            "set -euo pipefail",
            'test -n "$V"',
            'echo "version=$V" >> "$GITHUB_OUTPUT"',
        ]
        out = subprocess.run(["sed", "-nE", read[1], str(_ROOT / _HOME)], capture_output=True, text=True, check=True)
        assert out.stdout.strip() == home()["prometheus"]


def test_the_installer_gets_the_grafana_version_from_the_home() -> None:
    script = (_ROOT / _SCRIPTS / "install-slm.sh").read_text(encoding="utf-8")
    assert '${GRAFANA_VERSION:-$(bash "${SCRIPT_DIR}/lib/tool-image-version.sh" grafana/grafana)}' in script

    def ask(image: str) -> subprocess.CompletedProcess[str]:
        helper = str(_ROOT / _SCRIPTS / "lib" / "tool-image-version.sh")
        return subprocess.run(["bash", helper, image], capture_output=True, text=True, check=False)

    assert ask("grafana/grafana").stdout.strip() == home()["grafana"]
    unknown = ask("grafana/unknown")
    assert (unknown.returncode, unknown.stdout) == (1, "") and "FATAL" in unknown.stderr


def test_every_statement_is_a_pinned_copy_equal_to_the_home() -> None:
    files = REACH.examined(_ROOT)
    found = {p.relative_to(_ROOT).as_posix(): sites(p.read_text(encoding="utf-8")) for p in files}
    REACH.completed(files)
    stated = {rel: s for rel, s in found.items() if s}
    counted = dict(Counter((rel, t) for rel, s in stated.items() for t, _ in s))
    assert counted == _PINNED, f"a (file, tool) statement outside the pinned set (#19329): {counted}"
    want = home()
    differ = [
        f"{rel}: {t} {v}"
        for rel, s in stated.items()
        for t, v in s
        if v != want[t] and (rel, t, v) not in _KNOWN_EXCEPTIONS
    ]
    assert not differ, f"differs from {_HOME} {home()} (#19329): {differ}"


@pytest.mark.parametrize(
    "text,expected",
    [
        ('prometheus_version: "2.48.0"\n', [("prometheus", "2.48.0")]),
        ("grafana_version: latest\n", [("grafana", "latest")]),
        ("grafana_version=latest\n", [("grafana", "latest")]),
        ('node_exporter_version: "1.7.0"\n', [("node_exporter", "1.7.0")]),
        ('node_exporter_version: "1.8.0-rc.0"\n', [("node_exporter", "1.8.0-rc.0")]),
        ('node-exporter_version: "1.7.0"\n', [("node_exporter", "1.7.0")]),
        ("    image: prom/node-exporter:v1.8.0\n", [("node_exporter", "1.8.0")]),
        ("    image: quay.io/prometheus/node-exporter:v1.8.0\n", [("node_exporter", "1.8.0")]),
        ("NODE_EXPORTER_VERSION=1.8.0\n", [("node_exporter", "1.8.0")]),
        ('url="v${NODE_EXPORTER_VERSION:-1.8.0}"\n', [("node_exporter", "1.8.0")]),
        ("    image: prom/prometheus:v2.53.0\n", [("prometheus", "2.53.0")]),
        ("    image: grafana/grafana\n", [("grafana", "latest")]),
        ('grafana_version: "11.1.0"  # pinned copy\n', [("grafana", "11.1.0")]),
        ("    image: grafana/grafana:10.2.0@sha256:abc\n", [("grafana", "10.2.0")]),
        ("    image: docker.io/grafana/grafana:10.2.0\n", [("grafana", "10.2.0")]),
        ('    image: "grafana/grafana:10.2.0"\n', [("grafana", "10.2.0")]),
        ("    image: grafana/grafana:10.2.0-ubuntu\n", [("grafana", "10.2.0-ubuntu")]),
        ("    image: prom/prometheus:v2.48.0 # pinned\n", [("prometheus", "2.48.0")]),
        ("    image: grafana/grafana:${G:-10}\n", [("grafana", "${G:-10}")]),
        ("    image: grafana/grafana-oss:10.2.0\n", [("grafana", "10.2.0")]),
        ("GRAFANA_VERSION=10.2.0\n", [("grafana", "10.2.0")]),
        ('apt-get install -y "grafana=${GRAFANA_VERSION:=10.2.0}"\n', [("grafana", "10.2.0")]),
        ("apt-get install -y grafana=10.2.0\n", [("grafana", "10.2.0")]),
        ("    apt-get install -y -qq grafana\n", [("grafana", "latest")]),
        ("    apt-get install -y -qq prometheus\n", [("prometheus", "latest")]),
        ('loki_version: "2.9.2"\n', [("loki", "2.9.2")]),
        ("    image: grafana/loki:2.9.2\n", [("loki", "2.9.2")]),
        ("    image: grafana/promtail:2.9.2\n", [("promtail", "2.9.2")]),
    ],
)
def test_each_statement_shape_is_read(text: str, expected: list[tuple[str, str]]) -> None:
    assert sites(text) == expected


def test_references_are_not_statements() -> None:
    assert not sites('GRAFANA_VERSION="$(sed -n p x)"\napt-get install -y "grafana=${GRAFANA_VERSION}"\n')
    assert not sites('    name: "grafana={{ grafana_version }}"\n    release_version: "{{ prometheus_version }}"\n')
