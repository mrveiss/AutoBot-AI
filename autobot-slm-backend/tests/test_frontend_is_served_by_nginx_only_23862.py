# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No playbook puts a development server beside the nginx that serves the frontend (#23862).

``enable-tls.yml`` installed ``autobot-frontend.service``, a Vite development server, on nginx's port, and
``manage_services.yml`` started it. The second half covers ``manage_services.yml``'s own actions (#23867).
"""

import base64
import re
from pathlib import Path

import jinja2
import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_UNIT = "autobot-frontend"
_SERVICE_MODULES = ("systemd", "service", "ansible.builtin.systemd", "ansible.builtin.service")
_COMMANDS = ("command", "shell", "ansible.builtin.command", "ansible.builtin.shell")
_SYSTEMCTL = re.compile(rf"systemctl\s+(?:-\S+\s+)*(?:re)?start\s+{_UNIT}(?:\.service)?(?![\w.-])")
_WRITERS = ("template", "copy", "ansible.builtin.template", "ansible.builtin.copy")
#: file -> why it may still name the unit. Only shrinks.
_ALLOWED = {
    "roles/dependency_patching/handlers/main.yml": "#23870 corrects the unit names of this role",
    "roles/frontend/handlers/main.yml": "nothing notifies this handler; parked with the unit's template (#12767)",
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
    # _shared/tasks/restart_unit.yml restarts the unit it is given in this variable (#20772)
    if str(task.get("restart_unit_name", "")).removesuffix(".service") == _UNIT:
        return True
    if any(_SYSTEMCTL.search(str(task.get(m, ""))) for m in _COMMANDS):
        return True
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
        ("{include_tasks: restart_unit.yml, vars: {restart_unit_name: autobot-frontend}}", True),
        ("{shell: systemctl restart autobot-frontend}", True),
        ("{ansible.builtin.command: {cmd: systemctl start autobot-frontend.service}}", True),
        ("{include_tasks: restart_unit.yml, vars: {restart_unit_name: nginx}}", False),
        ("{shell: systemctl stop autobot-frontend}", False),
        ("{systemd: {name: autobot-frontend, state: stopped, enabled: false}}", False),
        ("{systemd: {name: autobot-frontend-dev, state: started}}", False),
        ("{systemd: {name: nginx, state: started}}", False),
    ],
)
def test_the_scan_tells_running_from_stopping(task: str, found: bool) -> None:
    assert _offends([{"tasks": [yaml.safe_load(task)]}]) is found


def _tls_tasks() -> tuple[list[dict], dict]:
    """The frontend play's tasks, and the one block among them that changes the site."""
    (play,) = [p for p in _load(_ANSIBLE / "enable-tls.yml")[0] if p["hosts"] == "frontend"]
    (change,) = [t for t in play["tasks"] if "block" in t]
    return play["tasks"], change


def test_enabling_tls_points_the_site_at_the_certificate_and_loads_it() -> None:
    tasks, change = _tls_tasks()
    _, edit, check = change["block"]
    spec = edit["ansible.builtin.replace"]
    site = "    ssl_certificate /old/cert.pem;\n    ssl_certificate_key /old/key.pem;\n    ssl_protocols TLSv1.3;\n"
    for item in edit["loop"]:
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
    assert check["ansible.builtin.command"] == "nginx -t"
    (reload,) = [t for t in tasks if t.get("ansible.builtin.systemd", {}).get("state") == "reloaded"]
    (stop,) = [t for t in tasks if t.get("ansible.builtin.systemd", {}).get("name") == _UNIT]
    assert stop["ansible.builtin.systemd"]["state"] == "stopped" and not stop["ansible.builtin.systemd"]["enabled"]
    # The development server holds the port nginx needs, so it goes first.
    assert tasks.index(change) < tasks.index(stop) < tasks.index(reload)


_CO_LOCATED = "    ssl_certificate /new.pem;\n    ssl_certificate_key /new.key;\n    location / {\n"


@pytest.mark.parametrize(
    ("site", "accepted"),
    [
        (_CO_LOCATED, True),
        (_CO_LOCATED.replace("/new.pem", "/old.pem"), False),
        ("    # ssl_certificate /new.pem;\n" + _CO_LOCATED.replace("/new.pem", "/old.pem"), False),
        (_CO_LOCATED + "    ssl_certificate /old.pem;\n", False),
        (_CO_LOCATED.replace("location / {", "location = / {"), False),  # the SLM alone: "/" redirects to it
    ],
)
def test_the_site_of_the_slm_has_to_serve_the_frontend_with_the_certificate(site: str, accepted: bool) -> None:
    (task,) = [t for t in _tls_tasks()[0] if "slm_site_text" in t.get("vars", {})]
    known = {"slm_site": {"content": base64.b64encode(site.encode())}, "frontend_tls_cert": "/new.pem"}
    for name in ("slm_site_text", "slm_site_certs"):
        known[name] = _evaluate(task["vars"][name], **known)
    assert all(_evaluate(condition, **known) for condition in task["ansible.builtin.assert"]["that"]) is accepted


def test_the_site_of_the_slm_is_read_before_anything_changes() -> None:
    tasks, change = _tls_tasks()
    (read,) = [t for t in tasks if t.get("register") == "slm_site"]
    (verdict,) = [t for t in tasks if "slm_site_text" in t.get("vars", {})]
    (play,) = [p for p in _load(_ANSIBLE / "enable-tls.yml")[0] if p["hosts"] == "frontend"]
    assert read["ansible.builtin.slurp"]["src"] == "{{ slm_site_path }}"
    assert "slm_nginx_config | default('autobot-slm')" in play["vars"]["slm_site_path"]  # the role's own setting
    assert read["when"] == verdict["when"] == f"not {change['block'][1]['when']}"
    assert tasks.index(read) < tasks.index(verdict) < tasks.index(change)


def test_a_site_nginx_refuses_is_put_back_and_the_run_fails() -> None:
    _, change = _tls_tasks()
    before, edit, _ = change["block"]
    restore, stop = change["rescue"]
    path = edit["ansible.builtin.replace"]["path"]
    # nginx loads the enabled site, a link; "replace" follows it by itself, "copy" only when told to.
    assert path == "{{ frontend_site_path }}" and restore["ansible.builtin.copy"]["follow"] is True
    assert before["ansible.builtin.slurp"]["src"] == restore["ansible.builtin.copy"]["dest"] == path
    assert f"{before['register']}.content" in restore["ansible.builtin.copy"]["content"]
    assert "ansible.builtin.fail" in stop


def test_the_site_template_has_the_two_lines_the_playbook_changes() -> None:
    template = (_ANSIBLE / "roles/frontend/templates/nginx-frontend.conf.j2").read_text(encoding="utf-8")
    assert len(re.findall(r"^\s*ssl_certificate\s", template, re.M)) == 1
    assert len(re.findall(r"^\s*ssl_certificate_key\s", template, re.M)) == 1


def _backend_line_removal() -> dict:
    """The task that takes the backend address an earlier run wrote back out of the build env (#16258)."""
    (task,) = [t for t in _tls_tasks()[0] if t.get("ansible.builtin.lineinfile", {}).get("state") == "absent"]
    return task


@pytest.mark.parametrize(
    ("line", "removed"),
    [
        ("VITE_API_BASE_URL=https://backend.example.test:8443", True),
        ("VITE_API_BASE_URL=https://old-backend:9443", True),  # the address or port has changed since
        ("VITE_API_BASE_URL=https://2001:db8::10:8443", True),  # as the old template wrote an IPv6 host
        ("VITE_API_BASE_URL=https://[2001:db8::10]:8443", True),
        ("VITE_API_BASE_URL=https://backend.example.test:8443/api", False),
        ("VITE_API_BASE_URL=http://backend.example.test:8443", False),
        ("VITE_API_BASE_URL=https://backend.example.test", False),
        ("VITE_API_BASE_URL=", False),
        ("# VITE_API_BASE_URL=https://backend.example.test:8443", False),
        ("VITE_API_URL=https://backend.example.test:8443", False),
    ],
)
def test_only_a_line_the_playbook_can_have_written_is_removed(line: str, removed: bool) -> None:
    pattern = _backend_line_removal()["ansible.builtin.lineinfile"]["regexp"]
    assert bool(re.search(pattern, f"{line}\n")) is removed  # lineinfile searches the line with its newline


def test_the_removal_needs_no_variable_and_rebuilds_only_on_a_change() -> None:
    task = _backend_line_removal()
    assert "when" not in task and "changed_when" not in task
    assert "{{" not in task["ansible.builtin.lineinfile"]["regexp"]
    assert task["notify"] == "rebuild frontend" and task["become"] is True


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


def _evaluate(text: str, **known):
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)  # noqa: S701 - evaluates expressions, no HTML
    environment.filters["flatten"] = lambda lists: [item for one in lists for item in one]  # Ansible's filter
    environment.filters["b64decode"] = lambda value: base64.b64decode(value).decode()  # Ansible's filter
    environment.filters["regex_findall"] = lambda value, pattern: re.findall(pattern, value)  # Ansible's filter
    environment.tests["search"] = lambda value, pattern: re.search(pattern, value) is not None  # Ansible's test
    return environment.compile_expression(text.strip().removeprefix("{{").removesuffix("}}"))(**known)


def _verdict(play: dict, results: list[dict]) -> dict:
    known = {"optional_services": play["vars"]["optional_services"], "service_results": results}
    for name in ("absent_services", "allowed_absent", "failed_services", "managed_services"):
        known[name] = _evaluate(play["post_tasks"][-1]["vars"][name], **known)
    return known


def test_status_does_not_call_a_missing_unit_managed() -> None:
    """The systemd module fails on a missing unit only when it has to change something."""
    results = [
        {"item": "autobot-vnc", "failed": False, "status": {"LoadState": "not-found", "ActiveState": "inactive"}},
        {"item": "autobot-playwright", "failed": False, "status": {"LoadState": "loaded", "ActiveState": "active"}},
    ]
    known = _verdict(_manage(), results)
    assert known["absent_services"] == ["autobot-vnc"] and known["failed_services"] == []
    assert known["managed_services"] == ["autobot-playwright"]


def test_the_run_names_what_failed_and_what_is_not_installed() -> None:
    play = _manage()
    registers = [t["register"] for t in play["tasks"]]
    collect, _, verdict = play["post_tasks"]
    expression = collect["set_fact"]["service_results"]
    assert all(name in expression for name in registers)
    absent = "Could not find the requested service"
    seen = {
        registers[0]: {"results": [{"item": "nginx", "failed": True, "msg": f"{absent} nginx: host"}]},
        registers[1]: {"results": [{"item": "other", "skipped": True}]},
        registers[2]: {"results": [{"item": "worker", "failed": False}]},
        registers[3]: {"results": [{"item": "ollama", "failed": True, "msg": "Unable to start service ollama"}]},
        registers[5]: {"results": [{"item": "autobot-vnc", "failed": True, "msg": f"{absent} autobot-vnc: host"}]},
    }
    known = _verdict(play, _evaluate(expression, **seen))
    assert known["absent_services"] == ["nginx", "autobot-vnc"]
    assert known["failed_services"] == ["nginx", "ollama"]  # nginx is not optional, so its absence is a failure
    assert known["managed_services"] == ["worker", "ollama"]
    assert "failed_services | length == 0" in verdict["assert"]["that"]
