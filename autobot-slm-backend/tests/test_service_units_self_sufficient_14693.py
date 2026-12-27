# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""service_units.yml must not depend on its caller for privilege (#14693).

The file holds the SLM backend systemd unit definition. It was written for one
caller -- `slm_manager/tasks/main.yml`, which includes it from an escalating
context -- and #14668 added a second, the Play 1 include in
`update-all-nodes.yml`. No play in that playbook sets a play-level `become`;
every task declares its own. The include did not, so the template ran
unprivileged and died with "Destination /etc/systemd/system not writable".

That aborted Play 1 before the SLM restart, which meant the self-update never
restarted the service, the update-all resume hook never ran, and the whole job
wedged (#14683). It also meant the unit refresh that #14624/#14668 exist to
perform had never once run on the self-update path.

The playbook parses fine either way, so only a live run exposed it.

#15823 then satisfied the escalation test below by putting `become: true` on an
`include_tasks`. Ansible rejects that at parse time -- "'become' is not a valid
attribute for a TaskInclude" -- which aborted the whole self-update play and
broke code-sync on the live host. The guard had demanded something invalid, so
the tests here now check both directions: every task that can escalate does, no
include pretends to, and the files they include are read rather than trusted.

#14730 and #17185 extend the first rule from this one file to the whole
`slm_manager` role and to every shared task file: what a task may do is written
on the task, and not left to whoever includes it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from testkit.ansible_tasks import INCLUDE_KEYS, included_file, leaf_tasks, walk_tasks  # noqa: E402

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_SERVICE_UNITS = _ANSIBLE / "roles" / "slm_manager" / "tasks" / "service_units.yml"
_PLAYBOOK = _ANSIBLE / "playbooks" / "update-all-nodes.yml"
_HANDLERS = _ANSIBLE / "roles" / "slm_manager" / "handlers" / "main.yml"


_WHOLE = ("roles/slm_manager/tasks", "_shared/tasks", "roles/_shared/tasks")

#: Modules that decide or report on the controller and touch nothing on the node.
_CONTROL = {
    *("add_host", "assert", "debug", "fail", "import_role", "import_tasks", "include_role", "include_tasks"),
    *("include_vars", "meta", "pause", "set_fact", "setup", "uri", "wait_for", "wait_for_connection"),
}
#: Tasks that run on the node and rightly say nothing about privilege: part of the name, and why.
_NEEDS_NO_ROOT = {
    "Frontend: allocate a build id": "prints the time",
    "Detect NVIDIA GPU": "asks the driver, which answers any user",
}


def _load(path: Path):
    assert path.is_file(), f"file under test is missing: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_every_service_unit_task_escalates() -> None:
    """The regression: these tasks write systemd state and need root."""
    tasks = _load(_SERVICE_UNITS)
    assert tasks, "service_units.yml defines no tasks"
    missing = [t.get("name", "<unnamed>") for t in tasks if included_file(t) is None and t.get("become") is not True]
    assert not missing, (
        "these tasks write systemd state but rely on the caller to escalate, "
        f"which is what broke on the self-update path: {missing}"
    )


def test_no_service_unit_include_carries_become() -> None:
    """`become` on a TaskInclude is a parse-time error, not a stricter setting.

    Ansible rejects it outright -- "'become' is not a valid attribute for a
    TaskInclude" -- and rejects it while *parsing*, so it aborts the entire play
    before any task runs. #15823 added one here to satisfy the escalation test
    above, and took the self-update path down on the live host: code-sync failed
    at parse time and the operator saw a job that never progressed.

    This is the direction the escalation test structurally cannot express. That
    test asks "does every task escalate". This one asks "is escalation even
    legal here", and for an include the answer is no. A guard that only ever
    asks for *more* of a property cannot notice that the property is invalid.
    """
    offenders = [
        task.get("name", "<unnamed>")
        for task in _load(_SERVICE_UNITS)
        if included_file(task) is not None and "become" in task
    ]
    assert not offenders, (
        "these tasks set `become` on an include, which Ansible rejects at parse "
        f"time and which aborts the whole play: {offenders}. Escalation belongs "
        "on the tasks inside the included file."
    )


def test_every_included_task_file_escalates_on_its_own() -> None:
    """Exempting includes is only safe because this reads what they include.

    Without this test the exemption in `test_every_service_unit_task_escalates`
    *is* the bypass: move privileged work into a separate file, include it, and
    nothing demands escalation anywhere -- the include is exempt for being an
    include, and the included file is never read. That is the #14693 defect with
    one more level of indirection, and it would pass every other test here.
    """
    includes = [
        (task.get("name", "<unnamed>"), included_file(task))
        for task in _load(_SERVICE_UNITS)
        if included_file(task) is not None
    ]
    assert includes, (
        "service_units.yml includes no task files, so this guard examined "
        "nothing. It is not passing -- it is vacuous. Delete it or fix the sweep."
    )

    reached, unescalated = 0, []
    for task_name, target in includes:
        path = _SERVICE_UNITS.parent / target
        assert path.is_file(), f"{task_name} includes {target}, which does not exist"
        leaves = list(leaf_tasks(_load(path)))
        assert leaves, f"{target} defines no tasks, so {task_name} includes nothing"
        reached += len(leaves)
        unescalated += [f"{target}::{name}" for name, escalated in leaves if not escalated]

    assert not unescalated, (
        "these tasks run inside an included file without escalating, so the "
        f"include is a hole in the #14693 guarantee: {unescalated}"
    )
    assert reached >= len(includes), f"walked {reached} tasks across {len(includes)} includes"


def test_the_playbook_still_supplies_no_play_level_become() -> None:
    """Why the task file has to carry it itself.

    If a play ever sets `become` for the whole play, the reasoning above changes
    and this guard should be revisited deliberately rather than silently.
    """
    plays = _load(_PLAYBOOK)
    escalating = [p.get("name", "<unnamed>") for p in plays if p.get("become") is True]
    assert not escalating, (
        "a play now escalates for every task; service_units.yml no longer needs "
        f"to be self-sufficient for this caller — revisit #14693: {escalating}"
    )


def _unescalated_handlers(handlers: list, base: Path) -> list:
    """Names of handlers that perform privileged work without escalating, following an include.

    A direct handler must carry `become: true`. An `include_tasks` handler cannot (Ansible rejects it at parse
    time), so the file it includes is read: it escalates when every leaf task there does, or when the include
    passes it through `apply: {become: true}`. An include of a file without `become` is still flagged.
    """
    missing = []
    for handler in handlers:
        name = handler.get("name", "<unnamed>")
        target = included_file(handler)
        if target is None:
            if handler.get("become") is not True:
                missing.append(name)
            continue
        include = next(handler[k] for k in INCLUDE_KEYS if handler.get(k))
        applied = isinstance(include, dict) and (include.get("apply") or {}).get("become") is True
        leaves = list(leaf_tasks(_load(base / target)))
        if not applied and not (leaves and all(escalated for _, escalated in leaves)):
            missing.append(name)
    return missing


def test_every_handler_escalates() -> None:
    """The handlers these tasks notify need root too.

    `restart slm backend` carries `failed_when: false`, so an unprivileged
    restart does not fail the play -- the service just never restarts and
    nothing says so. That is the same silent no-restart the wedge turns on.
    """
    handlers = _load(_HANDLERS)
    assert handlers, "no handlers defined"
    missing = _unescalated_handlers(handlers, _HANDLERS.parent)
    assert not missing, f"these handlers perform privileged operations without escalating: {missing}"
    assert any(included_file(h) for h in handlers), "control: the handlers include the shared restart file"


def test_the_handler_guard_follows_an_include_and_still_flags_the_unescalated(tmp_path: Path) -> None:
    (tmp_path / "root.yml").write_text("- name: r\n  ansible.builtin.command: id\n  become: true\n", encoding="utf-8")
    (tmp_path / "plain.yml").write_text("- name: p\n  ansible.builtin.command: id\n", encoding="utf-8")
    handlers = yaml.safe_load(
        "- name: via escalating file\n  ansible.builtin.include_tasks: root.yml\n"
        "- name: via plain file\n  ansible.builtin.include_tasks: plain.yml\n"
        "- name: via apply\n  ansible.builtin.include_tasks:\n    file: plain.yml\n    apply:\n      become: true\n"
        "- name: direct with become\n  ansible.builtin.command: id\n  become: true\n"
        "- name: direct without become\n  ansible.builtin.command: id\n"
    )
    assert _unescalated_handlers(handlers, tmp_path) == ["via plain file", "direct without become"]


def test_play_one_still_includes_the_shared_task_file() -> None:
    """The caller that exposed the defect must stay wired.

    Without this, deleting the include would turn both tests above green while
    reintroducing the stale-unit drift #14624 closed.
    """
    plays = _load(_PLAYBOOK)
    includes = [
        task
        for task in walk_tasks(plays)
        if (
            (task.get("ansible.builtin.include_role") or task.get("include_role") or {}).get("tasks_from")
            == "service_units.yml"
        )
    ]
    assert includes, "no play includes service_units.yml — the self-update path renders no unit again"


def _silent_about_privilege(tasks: list, inherited: bool = False) -> list[str]:
    """Names of the tasks that act on a node and neither set `become` nor sit in a block that does.

    `become: false` is an answer. A task delegated to localhost runs in the code tree as the account that
    started the run, which owns it.
    """
    silent = []
    for task in tasks:
        declared = inherited or "become" in task
        parts = [task[key] for key in ("block", "rescue", "always") if task.get(key)]
        for part in parts:
            silent += _silent_about_privilege(part, declared)
        control = {str(key).rsplit(".", 1)[-1] for key in task} & _CONTROL
        if not (parts or declared or control or task.get("delegate_to") == "localhost"):
            silent.append(task.get("name", "<unnamed>"))
    return silent


def _silent_in(folder: str) -> list[str]:
    files = sorted((_ANSIBLE / folder).glob("*.yml"))
    assert len(files) >= 10, f"{folder}: the walk found only {len(files)} task files"
    return [f"{path.name}: {name}" for path in files for name in _silent_about_privilege(_load(path) or [])]


def test_every_task_that_others_include_says_whether_it_needs_root() -> None:
    silent = [name for folder in _WHOLE for name in _silent_in(folder)]
    unused = [part for part in _NEEDS_NO_ROOT if not any(part in name for name in silent)]
    assert not unused, f"these exemptions match no task any more; remove them: {unused}"
    missing = [name for name in silent if not any(part in name for part in _NEEDS_NO_ROOT)]
    assert not missing, f"add `become: true` (or `false`) to each of these tasks: {missing}"


def test_that_check_sees_a_task_whose_become_was_taken_out() -> None:
    for folder, name in zip(_WHOLE, ("main.yml", "stat_tls_certs.yml", "clean_legacy_dir.yml")):
        text = (_ANSIBLE / folder / name).read_text(encoding="utf-8")
        assert _silent_about_privilege(yaml.safe_load(text)) == []
        without = text.replace("  become: true\n", "", 1)
        assert len(_silent_about_privilege(yaml.safe_load(without))) == 1, f"{folder}/{name}"
