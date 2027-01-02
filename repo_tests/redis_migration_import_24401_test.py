# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The data migration replaces a Redis only when it was asked and nothing speaks against it (#24401).

The playbook's questions are run with a stand-in ``redis-cli``; its decision and its key count are rendered with plain
Jinja and stand-ins for Ansible's ``bool``, ``search`` and ``regex_findall``. No host and no Redis are involved.
"""

from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path

import jinja2.nativetypes
import pytest
from repo_tests._ansible_tasks import eval_when, load_tasks, named
from repo_tests._redis_dump_harness import _ANSIBLE, _IMPORT, _MIGRATION, _SH, _program, _run

pytestmark = pytest.mark.skipif(_SH is None, reason="sh is required")

_EMPTY = "# Server\nprocess_id:41\n# Persistence\nloading:0\n# Replication\nrole:master\n# Keyspace\n"
_HOLDS = _EMPTY + "db7:keys=3,expires=0,avg_ttl=0\n"
_SETTINGS = {"appendonly": "no", "dir": "/srv/redis", "dbfilename": "dump.rdb"}
_UNIT = "/system.slice/redis-stack-server.service"
#: The unit's main process is the wrapper script (40); the Redis that answers is its child (41), in the same group.
_MAIN_PID = "40"


def _import_tasks() -> list[dict]:
    return load_tasks(_IMPORT)


def _render(template: str, **names: object) -> object:
    env = jinja2.nativetypes.NativeEnvironment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = lambda v: str(v).strip().lower() in {"true", "yes", "1", "on"}
    env.filters["regex_findall"] = lambda v, pattern: re.findall(pattern, v)
    env.filters["quote"] = shlex.quote
    env.tests["search"] = lambda v, pattern: re.search(pattern, v) is not None
    env.tests["changed"] = lambda v: v["changed"]
    return env.from_string(template).render(**names)


def _fact(task: dict, name: str, **names: object) -> str:
    """A ``set_fact`` value, after the task's ``vars`` in the order they are written."""
    for key, template in task["vars"].items():
        names[key] = _render(template, **names)
    return str(_render(task["set_fact"][name], **names) or "").strip()


def _ask(programs, task: dict, **names: object) -> dict:
    """Run one ``script:`` question and return what Ansible would register."""
    command = _render(
        task["ansible.builtin.script"]["cmd"], playbook_dir=_ANSIBLE / "playbooks", redis_port=6390, **names
    )
    done = _run([str(_SH), "-c", f"{task['args']['executable']} {command}"], programs)
    return {"rc": done.returncode, "stdout": done.stdout, "stdout_lines": done.stdout.splitlines()}


def _refusal(
    tmp_path,
    info: str | None = _EMPTY,
    settings: dict | None = None,
    cgroup: str = f"0::{_UNIT}\n",
    unit: str = _UNIT,
    conf: str = "",
    **names: object,
) -> str:
    """The reason for not importing, for a Redis that answers with *info* and *settings*; None: it answers nothing."""
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "redis.conf").write_text(conf, encoding="utf-8")
    server = f"config_file:{programs / 'redis.conf'}\r\n"
    (programs / "info").write_text(server + (info or ""), encoding="utf-8")
    answers = "".join(
        f"  *'CONFIG GET {name}'*) printf \"$reply\" {name} '{value}' ;;\n"
        for name, value in {**_SETTINGS, **(settings or {})}.items()
    )
    # As redis-cli does on a terminal, which Ansible's `script` has: formatted unless --raw is given.
    terminal = """case "$*" in *--raw*) reply='%s\\n%s\\n' ;; *) reply='1) "%s"\\n2) "%s"\\n' ;; esac\n"""
    cases = f'{terminal}case "$*" in\n{answers}  *INFO*) cat "$HOME/info" ;;\nesac'
    _program(programs, "redis-cli", "exit 1" if info is None else cases)
    tasks = _import_tasks()
    registered = _ask(programs, named(tasks, "Ask this Redis what it holds"))
    question = named(tasks, "Ask this Redis how it keeps its data")
    results = [_ask(programs, question, item=item) for item in question["loop"]]
    argv = named(tasks, "Look for an append-only setting")["command"]["argv"]
    argv = [str(_render(part, _redis_info=registered)) for part in argv]
    names["_redis_conf"] = {"rc": _run(argv, programs).returncode}
    _program(programs, "systemctl", f'case "$*" in *ControlGroup*) echo "{unit}" ;; *) echo {_MAIN_PID} ;; esac')
    shown = _run(named(tasks, "Ask which control group the unit has")["command"].split(), programs)
    names["_redis_unit"] = {"stdout": shown.stdout}
    asked = named(tasks, "Ask which control group the Redis that answers is in")
    pid = _render(asked["vars"]["_pid"], _redis_info=registered)
    read = _render(asked["command"]["argv"][1], _pid=pid or "")
    assert read == ("/proc/41/cgroup" if "process_id" in (info or "") else "/proc/0/cgroup")
    names["_redis_cgroup"] = {"stdout": cgroup}
    decide = named(tasks, "Decide whether the dump may replace what is there")
    return _fact(
        decide, "migration_redis_refusal", _redis_info=registered, _redis_settings={"results": results}, **names
    )


def test_an_empty_redis_is_imported_into(tmp_path):
    assert _refusal(tmp_path) == ""


def test_data_in_any_database_stops_the_import(tmp_path):
    assert "holds data" in _refusal(tmp_path, info=_HOLDS)


def test_the_operator_may_replace_the_data(tmp_path):
    assert _refusal(tmp_path, info=_HOLDS, migration_replace_target_data="true") == ""


@pytest.mark.parametrize("info", [None, "NOAUTH Authentication required.\n"])
def test_a_redis_that_cannot_be_asked_counts_as_holding_data(tmp_path, info):
    """Nor can it say how it keeps its data, so the operator's variable does not get past it."""
    refusal = _refusal(tmp_path, info=info, migration_replace_target_data="true")

    assert "treated as holding data" in refusal


def test_a_redis_that_still_loads_is_refused_whatever_was_passed(tmp_path):
    loading = _EMPTY.replace("loading:0", "loading:1")

    assert "still loading" in _refusal(tmp_path, info=loading, migration_replace_target_data="true")


@pytest.mark.parametrize(
    "cgroup",
    [
        f"0::{_UNIT}\n",
        f"12:memory:/system.slice\n1:name=systemd:{_UNIT}\n0::{_UNIT}\n",
        f"11:cpu,cpuacct:/\n1:name=systemd:{_UNIT}",
    ],
    ids=["v2", "hybrid", "v1"],
)
def test_a_child_of_the_units_wrapper_is_the_units_redis(tmp_path, cgroup):
    assert _refusal(tmp_path, cgroup=cgroup) == ""


def test_a_unit_inside_a_container_is_compared_with_the_same_whole_path(tmp_path):
    inside = f"/lxc/node{_UNIT}"

    assert _refusal(tmp_path, unit=inside, cgroup=f"0::{inside}\n") == ""


@pytest.mark.parametrize(
    "cgroup",
    [
        "0::/system.slice/docker-1f2e.scope\n",
        "0::/system.slice/my-redis-stack-server.service\n",
        f"0::{_UNIT}.d\n",
        f"0::/lxc/node{_UNIT}\n",
        f"4:memory:{_UNIT}\n1:name=systemd:/user.slice\n",
        "",
    ],
)
def test_a_redis_outside_the_unit_is_refused(tmp_path, cgroup):
    assert "not a process of the unit" in _refusal(tmp_path, cgroup=cgroup, migration_replace_target_data="true")


def test_a_unit_without_a_control_group_is_refused(tmp_path):
    assert "not a process of the unit" in _refusal(tmp_path, unit="", migration_replace_target_data="true")


@pytest.mark.parametrize("line", ["appendonly yes\n", '  appendonly "yes"\n'])
def test_a_file_that_turns_the_append_only_file_on_stops_the_import(tmp_path, line):
    assert "configuration file" in _refusal(tmp_path, conf=line, migration_replace_target_data="true")


def test_contrast_a_file_that_leaves_it_off_does_not(tmp_path):
    assert _refusal(tmp_path, conf="# appendonly yes\nappendonly no\n") == ""


def test_the_copies_of_a_run_are_named_by_its_own_time_and_never_written_over():
    replace = named(_import_tasks(), "Replace the Redis data")
    swap = named(replace["block"], "Replace the data of the stopped Redis")["block"]
    names = [task["name"] for task in swap]

    assert "date_time" not in str(replace)
    assert names.index("Never write over an earlier copy") < names.index("Keep the existing Redis data")
    assert swap[names.index("Never write over an earlier copy")]["when"] == "_redis_copy_stat.stat.exists"


def test_an_append_only_file_stops_the_import(tmp_path):
    refusal = _refusal(tmp_path, settings={"appendonly": "yes"}, migration_replace_target_data="true")

    assert "append-only" in refusal


def test_a_replica_stops_the_import(tmp_path):
    assert "replica" in _refusal(tmp_path, info=_EMPTY.replace("role:master", "role:slave"))


@pytest.mark.parametrize("settings", [{"dir": ""}, {"dbfilename": "../dump.rdb"}])
def test_an_unknown_data_file_stops_the_import(tmp_path, settings):
    assert "where it keeps its data" in _refusal(tmp_path, settings=settings)


def test_the_migration_reaches_redis_only_through_these_tasks():
    (play,) = [play for play in load_tasks(_MIGRATION) if play["hosts"] == "database"]
    block = named(play["tasks"], "Import the Redis data")

    assert "migration_redis_dump_taken" in block["when"]
    assert "systemd" not in str(block)
    assert block["block"][-1]["include_tasks"] == "../_shared/tasks/import_redis_dump.yml"
    assert "failed_when" not in named(block["block"], "Transfer Redis data")
    assert play["any_errors_fatal"] is True


def test_redis_is_stopped_only_when_nothing_speaks_against_it():
    tasks = _import_tasks()
    replace = named(tasks, "Replace the Redis data")
    names = [task["name"] for task in tasks]

    assert names.index("Decide whether the dump may replace what is there") < names.index(replace["name"])
    assert replace["when"] == "migration_redis_refusal | length == 0"
    # the stop for the import, and the one before the previous data file is put back
    assert str(tasks).count("'state': 'stopped'") == str(replace).count("'state': 'stopped'") == 2
    stop = named(replace["block"], "Stop Redis for the import")
    assert named(stop["block"], "Stop Redis service")["systemd"]["state"] == "stopped"


@pytest.mark.parametrize(("optional", "fails"), [(False, True), (True, False)])
def test_a_run_of_its_own_fails_and_a_full_deployment_goes_on(optional, fails):
    when = named(_import_tasks(), "Fail a run that must not go on")["when"]

    assert eval_when(when, migration_redis_refusal="it holds data", migration_redis_optional=optional) is fails


def test_the_full_deployment_never_replaces_data_and_the_summary_says_what_happened():
    full = (_ANSIBLE / "playbooks" / "deploy-full.yml").read_text(encoding="utf-8")
    summary = named(load_tasks(_MIGRATION)[-1]["tasks"], "Create migration summary")["copy"]["content"]

    assert "migration_redis_optional: true" in full
    assert "migration_replace_target" not in full
    assert "{{ migration_redis_summary }}" in summary


def test_the_old_data_is_copied_and_redis_started_whatever_happens():
    replace = named(_import_tasks(), "Replace the Redis data")
    swap = named(replace["block"], "Replace the data of the stopped Redis")

    assert named(swap["block"], "Keep the existing Redis data")["command"]["argv"][:2] == ["cp", "-p"]
    assert "failed_when" not in named(swap["block"], "Import Redis dump")
    way_back = named(swap["rescue"], "Run Redis on the data from before")["block"]
    assert named(way_back, "Start Redis on the data from before")["systemd"]["state"] == "started"


@pytest.mark.parametrize(
    ("check", "loaded", "expected"),
    [
        ("5 keys read\n1 expires\n0 already expired", "db0:keys=4,expires=0", "imported, 4 keys, which fits"),
        ("5 keys read\n1 expires\n0 already expired", "db0:keys=2\ndb3:keys=1", "MISMATCH"),
        ("5 keys read\n0 expires\n0 already expired", "", "MISMATCH"),
        ("", "db0:keys=4,expires=0", "imported, 4 keys now. NOT compared"),
    ],
)
def test_the_key_count_is_compared_with_the_dump_or_said_not_to_be(check, loaded, expected):
    task = named(named(_import_tasks(), "Replace the Redis data")["block"], "Compare the number of keys")

    result = _fact(
        task,
        "migration_redis_result",
        _redis_dump_check={"rc": 0, "stdout": check},
        _redis_loaded={"stdout": loaded},
    )

    assert result.startswith(expected), result


class _Failed(Exception):
    def __init__(self, task: str, msg: str) -> None:
        super().__init__(msg)
        self.task, self.msg = task, msg


def _node(tmp_path, before: str | None) -> dict:
    """A stand-in host: Redis serves what its data file held at its start, and does not start on a ``broken`` one."""
    programs, data = tmp_path / "bin", tmp_path / "redis"
    programs.mkdir()
    data.mkdir()
    if before is not None:
        (data / "dump.rdb").write_text(before, encoding="utf-8")
    start = 'start) if grep -qs broken "$HOME/../redis/dump.rdb"; then exit 1; fi; '
    serve = 'cat "$HOME/../redis/dump.rdb" > "$HOME/serving" 2>/dev/null || : > "$HOME/serving" ;;'
    stop = 'stop) [ ! -e "$HOME/stop-fails" ] || exit 1; rm -f "$HOME/serving" ;;'
    _program(programs, "systemctl", f'case "$1" in {start}{serve} {stop} esac')
    running = '[ -e "$HOME/serving" ] || exit 1\n'
    answers = """case "$*" in *appendonly*) printf 'appendonly\\nno\\n' ;; *INFO*) echo loading:0 ;; esac"""
    _program(programs, "redis-cli", running + answers)
    return {"programs": programs, "_redis_data_file": str(data / "dump.rdb"), "migration_stamp": "run1"}


def _apply(task: dict, node: dict) -> None:
    """One task of the replacement, on the stand-in host."""
    name, programs = task["name"], node["programs"]
    names = {key: value for key, value in node.items() if key != "programs"}

    def say(value: str) -> str:
        return str(_render(value, **names))

    if "fail" in task:
        raise _Failed(name, " ".join(say(task["fail"]["msg"]).split()))
    if "set_fact" in task:
        facts = task["set_fact"].items()
        node.update({key: _render(value, **names) if isinstance(value, str) else value for key, value in facts})
    elif "stat" in task:
        node[task["register"]] = {"stat": {"exists": Path(say(task["stat"]["path"])).exists()}}
    elif "command" in task:
        removes = task["command"].get("removes")
        there = removes is None or Path(say(removes)).exists()
        failed = there and _run([say(part) for part in task["command"]["argv"]], programs).returncode != 0
        node[task.get("register", "_")] = {"changed": there}  # registered whether or not it then fails, as Ansible does
        if failed:
            raise _Failed(name, "the command failed")
    elif "shell" in task:
        if _run([str(_SH), "-c", say(task["shell"])], programs).returncode != 0:
            raise _Failed(name, "the command failed")
    elif "copy" in task:
        shutil.copyfile(say(task["copy"]["src"]), say(task["copy"]["dest"]))
    elif "file" in task:
        Path(say(task["file"]["path"])).unlink(missing_ok=True)
    elif "systemd" in task:
        action = {"started": "start", "stopped": "stop"}[task["systemd"]["state"]]
        if _run([str(programs / "systemctl"), action, task["systemd"]["name"]], programs).returncode != 0:
            raise _Failed(name, f"{action} failed")
    elif "ansible.builtin.script" in task:
        node[task["register"]] = _ask(programs, task, **names)
        if node[task["register"]]["rc"] != 0:
            raise _Failed(name, "Redis did not answer")
    else:
        assert "wait_for" in task, f"the stand-in host does not know the task {name!r}"


def _carry_out(tasks: list[dict], node: dict) -> None:
    for task in tasks:
        if "when" in task and not _render("{{ " + task["when"] + " }}", **node):
            continue
        if "block" not in task:
            _apply(task, node)
            continue
        try:
            _carry_out(task["block"], node)
        except _Failed as failed:
            node["ansible_failed_task"] = {"name": failed.task}
            node["ansible_failed_result"] = {"msg": failed.msg}
            _carry_out(task["rescue"], node)


def _replace_data(
    tmp_path, before: str | None, dump: str, holds: bool = False, cp: str | None = None
) -> tuple[str, dict]:
    """Run the replacement of a stopped Redis's data with *dump*: (what it failed with, or "", and the host).

    *holds*: Redis held data before the stop. *cp*: a stand-in for ``cp``.
    """
    node = _node(tmp_path, before)
    if cp is not None:
        _program(node["programs"], "cp", cp)
    node["_redis_info"] = {"stdout": _HOLDS if holds else _EMPTY}
    received = tmp_path / "received.rdb"
    received.write_text(dump, encoding="utf-8")
    node["migration_received_dump"] = str(received)
    node["_redis_dir_stat"] = {"stat": {"pw_name": "redis", "gr_name": "redis"}}
    tasks = named(_import_tasks(), "Replace the Redis data")["block"]
    swap = named(tasks, "Replace the data of the stopped Redis")
    try:
        _carry_out([named(tasks, "Note the snapshot this run took"), swap], node)
    except _Failed as failed:
        return failed.msg, node
    return "", node


def _state(node: dict) -> tuple[str | None, str | None, str | None]:
    """(the data file, the copy this run made of it, what Redis serves)."""
    paths = [Path(node["_redis_data_file"]), Path(f"{node['_redis_data_file']}.backup-run1")]
    paths.append(node["programs"] / "serving")
    return tuple(path.read_text(encoding="utf-8") if path.exists() else None for path in paths)


def test_a_dump_that_loads_replaces_the_data(tmp_path):
    said, node = _replace_data(tmp_path, before="previous", dump="imported")

    assert said == ""
    assert _state(node) == ("imported", "previous", "imported")


def test_a_start_that_fails_puts_the_previous_file_back_and_starts_redis(tmp_path):
    said, node = _replace_data(tmp_path, before="previous", dump="broken")

    assert _state(node) == ("previous", "previous", "previous")
    assert "Start Redis service: start failed" in said
    assert "is the previous one again" in said and "dump.rdb.backup-run1 is kept" in said


def test_where_there_was_no_data_file_only_the_imported_one_is_removed(tmp_path):
    said, node = _replace_data(tmp_path, before=None, dump="broken")

    assert _state(node) == (None, None, "")
    assert "the imported one was removed" in said


def test_when_putting_back_fails_too_the_copy_is_named_and_kept(tmp_path):
    said, node = _replace_data(tmp_path, before="broken as it was", dump="broken")

    assert "Start Redis on the data from before" in said and "dump.rdb.backup-run1 and is kept" in said
    assert _state(node) == ("broken as it was", "broken as it was", None)


@pytest.mark.parametrize("before", ["previous", "broken as it was"], ids=["way back works", "way back fails"])
@pytest.mark.parametrize("holds", [True, False], ids=["snapshot taken", "no snapshot"])
def test_the_snapshot_is_offered_only_when_this_run_took_it(tmp_path, before, holds):
    said, node = _replace_data(tmp_path, before=before, dump="broken", holds=holds)

    snapshot = f"{node['_redis_data_file']}.before-migration-run1"
    assert (snapshot in said and "the file to go back to" in said) is holds, said


def test_a_copy_that_stops_part_way_is_not_called_the_previous_data(tmp_path):
    part_way = 'printf half > "$3"; exit 1'
    said, node = _replace_data(tmp_path, before="broken as it was", dump="imported", cp=part_way)

    assert "was not replaced" in said and "The copy of the previous data" not in said
    assert _state(node) == ("broken as it was", "half", None)


def test_a_put_back_that_stops_part_way_leaves_the_data_file_whole(tmp_path):
    part_way = 'case "$3" in *put-back*) printf half > "$3"; exit 1 ;; esac; exec /bin/cp "$@"'
    said, node = _replace_data(tmp_path, before="previous", dump="broken", cp=part_way)

    assert "Put the previous data file back" in said and "dump.rdb.backup-run1 and is kept" in said
    assert _state(node) == ("broken", "previous", None)
    assert not Path(f"{node['_redis_data_file']}.put-back-run1").exists()


def test_a_stop_that_fails_starts_redis_again_and_ends_the_run(tmp_path):
    node = _node(tmp_path, "previous")
    (node["programs"] / "stop-fails").write_text("", encoding="utf-8")
    stop = named(named(_import_tasks(), "Replace the Redis data")["block"], "Stop Redis for the import")

    with pytest.raises(_Failed, match="did not stop.*started again"):
        _carry_out([stop], node)

    assert _state(node) == ("previous", None, "previous")


def test_each_run_transfers_the_dump_under_its_own_name_and_removes_it():
    (play,) = [play for play in load_tasks(_MIGRATION) if play["hosts"] == "database"]
    whole = named(play["tasks"], "Import the Redis data")

    assert "migration_timestamp" in whole["vars"]["migration_dump_here"]
    here = "{{ migration_dump_here }}"
    assert named(whole["block"], "Transfer Redis data")["synchronize"]["dest"] == here
    assert whole["block"][-1]["vars"]["migration_received_dump"] == here
    assert whole["always"][0]["file"] == {"path": here, "state": "absent"}


def _checked(tmp_path, tool: str | None) -> tuple[int, str]:
    """(what the check of the dump ended with, the refusal it leads to) with *tool* as redis-check-rdb."""
    programs = tmp_path / "bin"
    programs.mkdir()
    if tool is not None:
        _program(programs, "redis-check-rdb", tool)
    tasks = _import_tasks()
    check = named(tasks, "Check the dump and count the keys")
    command = _render(check["shell"], migration_received_dump=str(tmp_path / "received.rdb"))
    done = _run([str(_SH), "-c", command], programs, path=str(programs))
    registered = {"rc": done.returncode, "stdout": done.stdout}
    refuse = named(tasks, "Refuse a dump that does not pass its check")
    names = {"migration_redis_refusal": "", "_redis_dump_check": registered}
    if not eval_when(refuse["when"], **names):
        return done.returncode, ""
    return done.returncode, str(_render(refuse["set_fact"]["migration_redis_refusal"], **names))


def test_a_dump_that_does_not_pass_its_check_is_refused_before_any_stop(tmp_path):
    ended, refusal = _checked(tmp_path, "echo 'Unexpected EOF reading RDB file'; exit 1")

    names = [task["name"] for task in _import_tasks()]
    assert ended == 1 and "does not accept the dump" in refusal and "ended with 1" in refusal
    assert "Unexpected EOF" not in refusal, "what the tool prints can name keys"
    assert named(_import_tasks(), "Check the dump and count the keys")["no_log"] is True
    assert names.index("Refuse a dump that does not pass its check") < names.index("Note why nothing is imported")
    assert names.index("Note why nothing is imported") < names.index("Replace the Redis data")


@pytest.mark.parametrize(("tool", "ended"), [("echo '5 keys read'", 0), (None, 127)], ids=["good", "no tool"])
def test_a_good_dump_and_a_host_without_the_tool_are_not_refused(tmp_path, tool, ended):
    assert _checked(tmp_path, tool) == (ended, "")


def test_a_dump_that_could_not_be_checked_is_said_not_to_be(tmp_path):
    task = named(named(_import_tasks(), "Replace the Redis data")["block"], "Compare the number of keys")

    result = _fact(
        task,
        "migration_redis_result",
        _redis_dump_check={"rc": 127, "stdout": ""},
        _redis_loaded={"stdout": "db0:keys=4"},
    )

    assert result.startswith("imported, 4 keys now. NOT checked or compared"), result
