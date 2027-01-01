# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The AI Stack finds the user database and its password, or the run says that it did not (#21089, #21336).

Its reader knew only a credentials file that every update renames away. The env was then rendered without a
password, the run was green, and PostgreSQL refused every login of the process.
"""

from __future__ import annotations

from pathlib import Path

import jinja2
import pytest
import yaml
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_READER = _ANSIBLE / "_shared" / "tasks" / "read_postgres_app_credentials.yml"
_AI = _ANSIBLE / "roles" / "ai-stack"
_SINGLE_BOX = _ANSIBLE / "playbooks" / "provision-backend-db-single-box.yml"
_JINJA = jinja2.Environment(undefined=jinja2.ChainableUndefined)  # nosec B701  # repo-owned expressions, test data
_JINJA.filters["bool"] = lambda value: str(value).strip().lower() in ("1", "true", "yes")


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _render(expression: str, **variables) -> str:
    return _JINJA.from_string(str(expression)).render(**variables).strip()


def _holds(task: dict, **variables) -> bool:
    return all(_render("{{ " + str(c) + " }}", **variables) == "True" for c in task["when"])


def _named(tasks: list[dict], fragment: str) -> dict:
    return next(t for t in tasks if fragment in t["name"])


def _found(here: str = "", there: str = "") -> dict:
    """The reader's two results and what it exposes from them, on the node ``ai`` with the database on ``db``."""
    variables = {
        "inventory_hostname": "ai",
        "postgres_credentials_node": "db",
        "_postgres_app_password_here": {"stdout": here},
        "_postgres_app_password_there": {"stdout": there},
    }
    facts = _named(_yaml(_READER), "Expose")["ansible.builtin.set_fact"]
    return {name: _render(value, **variables) for name, value in facts.items()}


@pytest.mark.parametrize(
    ("here", "there", "password", "node"),
    [("own\n", "", "own", "ai"), ("", "remote", "remote", "db"), ("", "", "", "")],
)
def test_the_reader_says_which_node_had_the_password(here: str, there: str, password: str, node: str) -> None:
    assert _found(here, there) == {"_postgres_app_password_read": password, "_postgres_app_password_node": node}


@pytest.mark.parametrize(
    ("node", "here", "asks"), [("db", "", True), ("db", "own", False), ("ai", "", False), ("", "", False)]
)
def test_the_database_node_is_asked_only_when_this_node_has_no_password(node: str, here: str, asks: bool) -> None:
    task = _named(_yaml(_READER), "on the database's node")
    variables = {"postgres_credentials_node": node, "inventory_hostname": "ai"}
    assert _holds(task, _postgres_app_password_here={"stdout": here}, **variables) is asks
    assert _render(task["delegate_to"], **variables) == (node or "ai")
    assert task["ignore_unreachable"] is True


def test_both_reads_are_the_same_command_and_stay_out_of_the_log() -> None:
    reads = [t for t in _yaml(_READER) if "ansible.builtin.shell" in t]
    assert len(reads) == 2 and reads[0]["ansible.builtin.shell"] == reads[1]["ansible.builtin.shell"]
    assert all(t["no_log"] is True for t in _yaml(_READER))
    assert all(t["become"] is True for t in reads), "the file belongs to the service account, mode 0600"


def test_the_readers_path_is_the_one_the_postgresql_role_writes() -> None:
    written = _yaml(_ANSIBLE / "roles" / "postgresql" / "defaults" / "main.yml")
    path = f"{written['postgresql_credentials_dir']}/{written['postgresql_credentials_file']}"
    assert _path_read() == path
    assert _render(_yaml(_SINGLE_BOX)[0]["vars"]["autobot_creds_file"]) == path


def _path_read(task: int = 0, **variables) -> str:
    return _render(_yaml(_READER)[task]["vars"]["_credentials_path"], **variables)


def test_the_other_nodes_file_is_where_that_nodes_variables_say() -> None:
    """``delegate_to`` moves the command and not the variables, so this node's own path would be read there."""
    here = {"postgresql_credentials_dir": "/here", "postgresql_credentials_file": "h.env"}
    there = {"postgresql_credentials_dir": "/there", "postgresql_credentials_file": "t.env"}
    variables = {**here, "postgres_credentials_node": "db", "hostvars": {"db": there}}
    assert (_path_read(0, **variables), _path_read(1, **variables)) == ("/here/h.env", "/there/t.env")
    assert _path_read(1, **{**variables, "hostvars": {"db": {}}}) == "/etc/autobot/db-credentials.env"
    assert _path_read(0, **variables, postgres_credentials_path="/chosen/c.env") == "/chosen/c.env"


@pytest.mark.parametrize(
    ("variables", "host"),
    [
        ({"_postgres_app_password_node": "ai"}, "127.0.0.1"),  # pragma: allowlist secret
        ({"_postgres_app_password_node": "db"}, "db.invalid"),  # pragma: allowlist secret
        ({"_postgres_app_password_node": "local-db"}, "lan.invalid"),  # pragma: allowlist secret
        ({"_postgres_app_password_node": "no-address"}, ""),  # pragma: allowlist secret
        ({"_postgres_app_password_node": ""}, "127.0.0.1"),
        (
            {"_postgres_app_password_node": "db", "backend_postgres_host": "set.invalid"},  # pragma: allowlist secret
            "set.invalid",
        ),
    ],
    ids=[
        "same node",
        "another node",
        "a node this run reaches over loopback",
        "a node without an address",
        "no password",
        "set by the operator",
    ],
)
def test_the_ai_stack_dials_the_node_the_database_is_on(variables: dict, host: str) -> None:
    hostvars = {
        "db": {"ansible_host": "db.invalid"},
        "local-db": {"ansible_host": "127.0.0.1", "network_address": "lan.invalid"},
        "no-address": {"ansible_host": "127.0.0.1"},
    }
    variables = {"inventory_hostname": "ai", "hostvars": hostvars, **variables}
    derived = _render(_yaml(_AI / "defaults" / "main.yml")["ai_postgres_host"], **variables)
    template = (_AI / "templates" / "ai-stack.env.j2").read_text(encoding="utf-8")
    line = next(ln for ln in template.splitlines() if ln.startswith("AUTOBOT_POSTGRES_HOST="))
    assert _render(line, ai_postgres_host=derived, **variables) == f"AUTOBOT_POSTGRES_HOST={host}"
    tasks = _yaml(_AI / "tasks" / "env_files.yml")
    stop = _named(tasks, "Fail when the user database's node has no address")
    assert _holds(stop, ai_postgres_host=derived, **variables) is (host == "")
    assert tasks.index(stop) < next(i for i, t in enumerate(tasks) if "ansible.builtin.template" in t)


def test_the_ai_stack_asks_the_backends_node() -> None:
    include = _named(_yaml(_AI / "tasks" / "env_files.yml"), "Read the role-managed Postgres app password")
    asked = include["vars"]["postgres_credentials_node"]
    assert _render(asked, ai_backend_node="be", ai_stack_assigned="True") == "be"
    assert _render(asked, ai_backend_node="be", ai_stack_assigned="False") == "", "ChromaDB alone needs no password"
    node = _yaml(_AI / "defaults" / "main.yml")["ai_backend_node"]
    assert _render(node, groups={"backend": ["be"], "main": ["m"]}) == "be"
    assert _render(node, groups={"main": ["m"]}) == "m"
    assert _render(node, groups={}) == ""


def _required(**variables) -> str:
    defaults = _yaml(_AI / "defaults" / "main.yml")
    assigned = _render(defaults["ai_stack_assigned"], **variables)
    return _render(defaults["ai_postgres_password_required"], ai_stack_assigned=assigned, **variables)


@pytest.mark.parametrize(
    ("variables", "required"),
    [
        ({"node_roles_declared": ["ai-stack"]}, "True"),
        ({"node_roles_declared": ["autobot-ai-stack", "chromadb"]}, "True"),
        ({"node_roles": ["ai-stack"]}, "True"),
        ({}, "True"),
        ({"node_roles_declared": ["chromadb"], "node_roles": ["chromadb", "ai-stack"]}, "False"),
        ({"node_roles_declared": ["tts-worker"]}, "False"),
        ({"node_roles_declared": ["chromadb"], "role_list": ["ai-stack"]}, "True"),
    ],
    ids=["declared", "its other name", "static inventory", "no roles named", "only detected", "tts only", "explicit"],
)
def test_the_password_is_required_where_the_ai_stack_is_assigned(variables: dict, required: str) -> None:
    """No case names a backend: a run for selected nodes leaves its node out of the inventory."""
    assert _required(**variables) == required


def test_a_missing_database_password_fails_before_the_render() -> None:
    tasks = _yaml(_AI / "tasks" / "env_files.yml")
    task = _named(tasks, "Fail when the user database's password was not found")
    needed = _required(node_roles_declared=["ai-stack"])
    for required, password, fails in ((needed, "", True), ("True", "set", False), ("False", "", False)):
        variables = {"ai_postgres_password_required": required, "backend_postgres_password": password}
        assert _holds(task, **variables) is fails, variables
    render = next(i for i, t in enumerate(tasks) if "ansible.builtin.template" in t)
    assert tasks.index(task) < render


@pytest.mark.parametrize(("file_exists", "key", "fails"), [(True, "", True), (True, "k", False), (False, "", False)])
def test_a_secrets_file_without_a_root_key_fails_before_the_render(file_exists: bool, key: str, fails: bool) -> None:
    tasks = _yaml(_AI / "tasks" / "env_files.yml")
    task = _named(tasks, "Fail when the SLM secrets file yields no root key")
    assert _holds(task, _slm_root_key_file_exists=file_exists, autobot_secrets_root_key=key) is fails
    assert tasks.index(task) < next(i for i, t in enumerate(tasks) if "ansible.builtin.template" in t)


@pytest.mark.parametrize(
    ("task_name", "value", "probe"),
    [
        (
            "Stop before dropping the Postgres password",
            "backend_postgres_password",
            "_ai_env_postgres_password_present",
        ),
        ("Stop before dropping the secrets root key", "autobot_secrets_root_key", "_ai_env_root_key_present"),
        ("Refuse to write an env file without the Redis", "ai_redis_password", "_ai_env_redis_password_present"),
    ],
    ids=["postgres", "root key", "redis"],
)
@pytest.mark.parametrize(
    ("new", "codes", "stops"),
    [("", [0, 1], True), ("", [2, 1], True), ("", [1, 1], False), ("", [], False), ("set", [0, 2], False)],
    ids=["a file has one", "a file is unreadable", "no file has one", "not probed", "a new one to render"],
)
def test_a_value_an_env_file_has_is_not_dropped(
    task_name: str, value: str, probe: str, new: str, codes: list[int], stops: bool
) -> None:
    """The probe's return codes: 0 found, 1 no file or no such line, 2 unreadable (#21156)."""
    task = _named(_yaml(_AI / "tasks" / "env_files.yml"), task_name)
    assert _holds(task, **{value: new, probe: {"results": [{"rc": rc} for rc in codes]}}) is stops


def test_the_single_box_playbook_keeps_the_password_across_an_update() -> None:
    """It wrote only the file the update renames away; a second run then gave the database a new password."""
    tasks = _yaml(_SINGLE_BOX)[0]["tasks"]
    assert _READER.name in _named(tasks, "Read existing autobot_app password")["ansible.builtin.include_tasks"]
    written = _named(tasks, "Write the AUTOBOT block")["ansible.builtin.blockinfile"]
    role = _named(_yaml(_ANSIBLE / "roles" / "postgresql" / "tasks" / "databases.yml"), "Save credentials to file")
    marker = role["ansible.builtin.blockinfile"]["marker"].replace("{{ db_env_prefix }}", "AUTOBOT")
    assert written["marker"] == marker, "one block, whoever writes it"
    settled = _named(tasks, "Settle the credentials file")["ansible.builtin.set_fact"]
    assert settled == {"_autobot_creds_path": "{{ autobot_creds_file }}"}
    read = _named(tasks, "Read existing autobot_app password")
    assert written["path"] == read["vars"]["postgres_credentials_path"] == "{{ _autobot_creds_path }}"


def test_the_single_box_playbook_leaves_one_password_line() -> None:
    """The role reads every line with the key, and an old file has one outside the block (#12907)."""
    tasks = _yaml(_SINGLE_BOX)[0]["tasks"]
    collapse = _named(tasks, "Leave one assignment for each AUTOBOT key")
    assert collapse["ansible.builtin.include_role"] == {"name": "postgresql", "tasks_from": "credentials_reconcile"}
    assert collapse["vars"] == {
        "db_env_prefix": "AUTOBOT",
        "postgresql_credentials_dir": "{{ _autobot_creds_path | dirname }}",
        "postgresql_credentials_file": "{{ _autobot_creds_path | basename }}",
    }
    assert tasks.index(collapse) > tasks.index(_named(tasks, "Write the AUTOBOT block"))
