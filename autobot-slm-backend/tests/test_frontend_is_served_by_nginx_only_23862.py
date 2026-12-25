# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No playbook puts a development server beside the nginx that serves the frontend (#23862).

``enable-tls.yml`` installed ``autobot-frontend.service``, a Vite development server, on nginx's port, and
``manage_services.yml`` started it. The second half covers ``manage_services.yml``'s own actions (#23867).
"""

import re
from pathlib import Path

import jinja2
import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_UNIT = "autobot-frontend"
_SERVICE_MODULES = ("systemd", "service", "ansible.builtin.systemd", "ansible.builtin.service")
_WRITERS = ("template", "copy", "ansible.builtin.template", "ansible.builtin.copy")
#: file -> why it may still name the unit. Only shrinks.
_ALLOWED = {
    "playbooks/deploy-full.yml": "#23836 removes the start; that change waits for #23825",
}


class _Loader(yaml.SafeLoader):
    """SafeLoader that reads Ansible's custom tags as plain data."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _mappings(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _mappings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _mappings(item)


def _names(spec: dict, task: dict) -> set[str]:
    name = str(spec.get("name", ""))
    items = task.get("loop") or task.get("with_items") or []
    names = {str(i) for i in items if isinstance(i, str)} if "{{ item }}" in name else {name}
    return {n.removesuffix(".service") for n in names}


def _runs_the_unit(task: dict) -> bool:
    for module in _SERVICE_MODULES:
        spec = task.get(module)
        if isinstance(spec, dict) and _UNIT in _names(spec, task):
            return spec.get("state") != "stopped"
    return False


def _installs_the_unit(task: dict) -> bool:
    specs = [task[m] for m in _WRITERS if isinstance(task.get(m), dict)]
    return any(str(spec.get("dest", "")).endswith(f"/{_UNIT}.service") for spec in specs)


def _offends(document) -> bool:
    return any(_runs_the_unit(task) or _installs_the_unit(task) for task in _mappings(document))


def _load(path: Path) -> list:
    return list(yaml.load_all(path.read_text(encoding="utf-8"), Loader=_Loader))  # noqa: S506 - SafeLoader subclass


def test_no_playbook_installs_or_starts_a_frontend_unit() -> None:
    paths = [p for ext in ("yml", "yaml") for p in _ANSIBLE.rglob(f"*.{ext}")]
    assert len(paths) >= 200, "the scan did not reach the ansible tree"
    naming = [p for p in paths if _UNIT in p.read_text(encoding="utf-8")]
    new = sorted({p.relative_to(_ANSIBLE).as_posix() for p in naming if _offends(_load(p))} - set(_ALLOWED))
    assert not new, f"nginx serves the frontend; no role installs {_UNIT}.service: {new}"


@pytest.mark.parametrize(
    ("task", "found"),
    [
        ("{systemd: {name: autobot-frontend, state: started}}", True),
        ("{ansible.builtin.systemd: {name: '{{ item }}', state: restarted}, loop: [nginx, autobot-frontend]}", True),
        ("{ansible.builtin.template: {src: a.j2, dest: /etc/systemd/system/autobot-frontend.service}}", True),
        ("{systemd: {name: autobot-frontend, state: stopped, enabled: false}}", False),
        ("{systemd: {name: autobot-frontend-dev, state: started}}", False),
        ("{systemd: {name: nginx, state: started}}", False),
    ],
)
def test_the_scan_tells_running_from_stopping(task: str, found: bool) -> None:
    assert _offends([{"tasks": [yaml.safe_load(task)]}]) is found


def _tls_tasks() -> list[dict]:
    (play,) = [p for p in _load(_ANSIBLE / "enable-tls.yml")[0] if p["hosts"] == "frontend"]
    return play["tasks"]


def test_enabling_tls_points_the_site_at_the_certificate_and_loads_it() -> None:
    tasks = _tls_tasks()
    (index,) = [i for i, t in enumerate(tasks) if "ansible.builtin.replace" in t]
    spec = tasks[index]["ansible.builtin.replace"]
    site = "    ssl_certificate /old/cert.pem;\n    ssl_certificate_key /old/key.pem;\n    ssl_protocols TLSv1.3;\n"
    for item in tasks[index]["loop"]:
        pattern, new = (
            jinja2.Template(spec[key]).render(
                item={"directive": item["directive"], "file": f"/new/{item['directive']}"}
            )
            for key in ("regexp", "replace")
        )
        site = re.sub(pattern, new, site, flags=re.MULTILINE)  # as ansible.builtin.replace does
    assert site.splitlines() == [
        "    ssl_certificate /new/ssl_certificate;",
        "    ssl_certificate_key /new/ssl_certificate_key;",
        "    ssl_protocols TLSv1.3;",
    ]
    checks = [i for i, t in enumerate(tasks) if t.get("ansible.builtin.command") == "nginx -t"]
    reloads = [i for i, t in enumerate(tasks) if t.get("ansible.builtin.systemd", {}).get("state") == "reloaded"]
    assert len(checks) == len(reloads) == 1 and index < checks[0] < reloads[0]


def test_the_site_template_has_the_two_lines_the_playbook_changes() -> None:
    template = (_ANSIBLE / "roles/frontend/templates/nginx-frontend.conf.j2").read_text(encoding="utf-8")
    assert len(re.findall(r"^\s*ssl_certificate\s", template, re.M)) == 1
    assert len(re.findall(r"^\s*ssl_certificate_key\s", template, re.M)) == 1


def _manage() -> dict:
    (play,) = _load(_ANSIBLE / "playbooks" / "manage_services.yml")[0]
    return play


@pytest.mark.parametrize(
    ("action", "state"),
    [("start", "started"), ("stop", "stopped"), ("restart", "restarted")]
    + [(action, "omitted") for action in ("status", "enable", "disable")],
)
def test_every_action_reaches_systemd(action: str, state: str) -> None:
    play = _manage()
    assert action in play["vars"]["valid_actions"]
    specs = [t["systemd"] for t in play["tasks"]]
    assert len(specs) == 6
    known = {"service_states": play["vars"]["service_states"], "service_action": action, "omit": "omitted"}
    assert {jinja2.Template(spec["state"]).render(**known) for spec in specs} == {state}


def test_a_service_that_failed_is_named_and_a_skipped_one_is_not() -> None:
    play = _manage()
    registers = [t["register"] for t in play["tasks"]]
    collect, _, verdict = play["post_tasks"]
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.filters["flatten"] = lambda lists: [item for one in lists for item in one]  # Ansible's filter

    def evaluate(text: str, **known):
        return environment.compile_expression(text.strip().removeprefix("{{").removesuffix("}}"))(**known)

    expression = collect["set_fact"]["service_results"]
    assert all(name in expression for name in registers)
    seen = {
        registers[0]: {"results": [{"item": "nginx", "failed": True}]},
        registers[1]: {"results": [{"item": "other", "skipped": True}]},
        registers[2]: {"results": [{"item": "worker", "failed": False}]},
    }
    results = evaluate(expression, **seen)
    assert [r["item"] for r in results] == ["nginx", "worker"]
    assert evaluate(verdict["vars"]["failed_services"], service_results=results) == ["nginx"]
    assert "failed_services | length == 0" in verdict["assert"]["that"]
