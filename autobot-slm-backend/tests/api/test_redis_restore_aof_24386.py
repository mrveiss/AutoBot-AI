# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored backup can be restored on a node whose Redis keeps an append-only file (#24386).

The node is played by ``_redis_restore_aof_node.py``. A node with the file off is covered by
test_redis_restore_24367.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import shlex
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.eventually import eventually
from services import backup_jobs, redis_save
from services.redis_cli_auth import RedisCliAuth
from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")
_played = importlib.import_module("_redis_restore_aof_node")

_SVC = _real_orm.SLM_ROOT / "services"
_, redis_restore_aof, redis_restore, backup_service = _real_orm.import_modules_with_real_orm(
    (),
    path_loaded={
        "services.service_restart": _SVC / "service_restart.py",
        "services.redis_restore_aof": _SVC / "redis_restore_aof.py",
        "services.redis_restore": _SVC / "redis_restore.py",
        "services.backup": _SVC / "backup.py",
    },
)
Backup = _real_orm.REAL_MODULES["models.database"].Backup

OLD, AppendOnlyNode = _played.OLD, _played.AppendOnlyNode
SAVED = b"REDIS rows of the backup, rather more of them"
NODE = SimpleNamespace(ip_address="192.0.2.10", ssh_user="autobot", ssh_port=22)
BEFORE = {"data": OLD, "aof": OLD}  # the files of the node before a restore


@pytest.fixture()
def node(tmp_path, monkeypatch) -> AppendOnlyNode:
    fake = AppendOnlyNode(tmp_path)
    monkeypatch.setattr(redis_restore, "run_command", fake.run)
    monkeypatch.setattr(redis_restore, "systemctl_redis", fake.systemctl)
    monkeypatch.setattr(redis_restore_aof, "run_systemctl_over_ssh", fake.stop_temporary)
    monkeypatch.setattr(redis_restore, "_UPLOAD_PARENT", str(tmp_path))
    monkeypatch.setattr(redis_restore, "RESTORE_STEP_TIMEOUT_S", 0)  # one question, not five minutes of them
    monkeypatch.setattr(redis_restore, "_RECOVERY_PAUSE_S", 0)
    monkeypatch.setattr(redis_restore_aof, "_POLL_S", 0)
    monkeypatch.setattr(redis_save, "_POLL_S", 0)
    return fake


@pytest.fixture()
def stored(tmp_path, monkeypatch) -> Path:
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", storage)
    path = storage / "bk1.rdb"
    path.write_bytes(SAVED)
    return path


async def _restore(path: Path, content: bytes = SAVED):
    row = Backup(
        backup_id="bk1",
        node_id="n1",
        service_type="redis",
        status="completed",
        backup_path=str(path),
        checksum=hashlib.sha256(content).hexdigest(),
    )
    service = backup_service.BackupService.__new__(backup_service.BackupService)
    return await service.execute_restore(FakeAsyncSession(default_result=[row]), row.backup_id, NODE)


def _only(node, pattern: str) -> Path:
    return next(node.directory.glob(pattern))


# --- a restore that works ----------------------------------------------------


async def test_the_backup_is_in_redis_and_in_a_new_append_only_folder(node, stored):
    ok, message = await _restore(stored)

    assert ok, message
    assert node.memory == SAVED and node.appendonly == "yes"
    assert node.files()["aof"] == SAVED and node.files()["data"] == SAVED
    assert node.temporary is None
    assert node.calls == ["copy", "build", "end", "save", "stop", "start"], "the files are made while Redis runs"
    assert "7 keys of the backup were loaded; keys that had expired by then are not counted" in message


async def test_a_later_restart_still_shows_the_restored_data(node, stored):
    ok, message = await _restore(stored)
    assert ok, message

    await node.systemctl([], "stop")
    await node.systemctl([], "start")

    assert node.memory == SAVED


async def test_the_data_from_before_is_kept_and_named(node, stored):
    ok, message = await _restore(stored)

    assert ok, message
    assert node.files() == {"data": SAVED, "aof": SAVED, "before-restore": OLD, "aof.before-restore": OLD}
    assert str(_only(node, "appendonlydir.before-restore-*")) in message
    assert str(_only(node, "dump.rdb.before-restore-*")) in message


async def test_the_temporary_server_is_what_the_running_one_says_it_is(node, stored):
    ok, message = await _restore(stored)

    assert ok, message
    line = next(c for c in node.commands if c.startswith("sudo systemd-run"))
    words = shlex.split(line)
    assert "RuntimeMaxSec=0" in words and "UMask=0022" in words and "OOMScoreAdjust=1000" in words
    server = words[words.index("--", 3) + 1 :]
    assert server[0] == "/opt/redis-stack/bin/redis-server"
    assert server[1:5] == ["--loadmodule", "/opt/redis-stack/lib/redisearch.so", "MAXSEARCHRESULTS", "10"]
    for name, value in (("--port", "0"), ("--save", ""), ("--appendonly", "no"), ("--databases", "16")):
        assert server[server.index(name) + 1] == value


async def test_the_configuration_file_with_its_loadmodule_lines_does_not_reach_the_temporary_server(node, stored):
    """The server reports that file; given it and ``--loadmodule`` as well, redis-server would end at once."""
    node.module_settings = {"search.timeout": "500"}

    ok, message = await _restore(stored)

    assert ok, message
    line = next(c for c in node.commands if c.startswith("sudo systemd-run"))
    assert "redis-stack.conf" not in line and shlex.split(line).count("--loadmodule") == 1
    assert "--search.timeout 500" in line, "what a module keeps as a setting is handed on"


async def test_the_password_is_on_no_command_line_and_not_given_to_the_temporary_server(node, stored, monkeypatch):
    secret = "x" * 12
    auth = RedisCliAuth(user_flag="--user default ", stdin=f"{secret}\n".encode())
    monkeypatch.setattr(redis_restore, "redis_cli_auth", lambda: auth)

    ok, message = await _restore(stored)

    assert ok, message
    assert not any(secret in command for command in node.commands)
    assert f"{secret}\n".encode() in node.inputs
    temporary = [command for command in node.commands if " -s " in command]
    assert temporary and all(command.startswith("sudo redis-cli -s ") for command in temporary)


def test_the_memory_a_dump_took_is_read_from_its_header(tmp_path):
    dump = tmp_path / "dump.rdb"
    head = b"REDIS0011\xfa\x08used-mem"
    for value, expected in ((b"\xc2\x00\x00\x10\x00", 1048576), (b"\x0a3000000000", 3000000000)):
        dump.write_bytes(head + value + b"\xfe\x00")
        assert redis_restore_aof.dump_used_memory(str(dump)) == expected
    dump.write_bytes(b"REDIS0011\xfe\x00")
    assert redis_restore_aof.dump_used_memory(str(dump)) is None


# --- refused before the stop -------------------------------------------------


def _untouched(node) -> bool:
    return "stop" not in node.calls and node.memory == OLD and node.files() == BEFORE and node.uploads() == []


@pytest.mark.parametrize(
    ("setting", "text"),
    [
        ({"version_fields": "redis_version:6.2.14\r\nredis_mode:standalone\r\n"}, "before version 7"),
        ({"append_dir_name": ""}, "did not name the folder"),
        ({"modules": '[{"name":"search","ver":1,"path":"/m.so","args":["PASS","a$b"]}]'}, "holds a $"),
        ({"module_settings": {"search.prefix": "$x"}}, "holds a $"),
        ({"version_fields": "redis_mode:cluster\r\n"}, "cluster"),
        ({"modules": '[{"name":"search","ver":1}]'}, "which modules"),
        ({"role": "slave"}, "replica"),
    ],
)
async def test_a_node_this_can_not_be_done_on_is_refused(node, stored, setting, text):
    for name, value in setting.items():
        setattr(node, name, value)

    ok, message = await _restore(stored)

    assert not ok and text in message and "Redis was not stopped" in message
    assert node.calls == [] and node.files() == BEFORE


@pytest.mark.parametrize(
    ("setting", "text"),
    [
        ({"available_kb": 0}, "free memory"),
        ({"maxmemory": 1}, "maxmemory"),
        ({"free_kb": 0}, "bytes free"),
        ({"fault": "room unknown"}, "did not say how much"),
        ({"fault": "no start"}, "could not be started"),
        ({"fault": "ends early"}, "ended before it loaded"),
        ({"fault": "never loads"}, "had not loaded"),
        ({"fault": "refuses config"}, "did not switch"),
        ({"fault": "rewrite fails"}, "could not write"),
        ({"fault": "no manifest"}, "not made completely"),
        ({"fault": "does not end"}, "has ended"),
    ],
)
async def test_a_step_that_fails_while_the_files_are_made_leaves_redis_running(node, stored, setting, text):
    for name, value in setting.items():
        setattr(node, name, value)
    content = SAVED
    if "maxmemory" in setting:
        content = b"REDIS0011\xfa\x08used-mem\xc2\x00\x00\x10\x00\xfe\x00"
        await asyncio.to_thread(stored.write_bytes, content)

    ok, message = await _restore(stored, content)

    assert not ok and text in message and "Redis was not stopped" in message
    assert _untouched(node)
    if "build" in node.calls:
        assert "end" in node.calls, "the temporary server is always ended"


async def test_a_restore_cancelled_while_the_files_are_made_ends_the_temporary_server(node, stored, monkeypatch):
    node.fault = "never loads"
    monkeypatch.setattr(redis_restore, "RESTORE_STEP_TIMEOUT_S", 600)
    task = asyncio.create_task(_restore(stored))
    await eventually(lambda: node.temporary is not None, watch=task)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert node.temporary is None and _untouched(node)


# --- failures after the stop -------------------------------------------------


def _runs_as_before(node) -> bool:
    files = node.files()
    return node.memory == OLD and files["data"] == OLD and files["aof"] == OLD and "aof.before-restore" not in files


@pytest.mark.parametrize(
    "setting",
    [{"stop_results": [False]}, {"swap": "lost"}, {"aof_swap_fails": True}, {"start_results": [False]}],
)
async def test_a_step_that_fails_after_the_stop_puts_both_back(node, stored, setting):
    for name, value in setting.items():
        setattr(node, name, value)

    ok, message = await _restore(stored)

    assert not ok and "Redis runs on the data it had before" in message
    assert "its append-only files hold every change up to the stop" in message
    assert _runs_as_before(node)


@pytest.mark.parametrize(
    ("setting", "text"),
    [({"live_aof_status": "err"}, "aof_last_bgrewrite_status"), ({"append_dir_name": "elsewhere"}, "mark")],
)
async def test_a_redis_that_does_not_keep_the_made_files_gets_its_old_ones_back(
    node, stored, monkeypatch, setting, text
):
    """``elsewhere``: the configuration file names another folder than the running server did."""
    if "append_dir_name" in setting:

        async def _start_then_read_elsewhere(base, action, timeout=0, real=node.systemctl):
            node.append_dir_name = setting["append_dir_name"] if node.calls.count("start") == 0 else _played.AOF
            return await real(base, action, timeout)

        monkeypatch.setattr(redis_restore, "systemctl_redis", _start_then_read_elsewhere)
    else:
        node.live_aof_status = setting["live_aof_status"]

    ok, message = await _restore(stored)

    assert not ok and text in message and "Redis runs on the data it had before" in message
    assert _runs_as_before(node)
    assert node.files()["aof.failed-restore"] == SAVED
    assert "what was in the append-only folder's place" in message


async def test_a_redis_that_starts_without_its_append_only_file_is_no_completed_restore(node, stored):
    node.configured = ("no", "dump.rdb")

    ok, message = await _restore(stored)

    assert not ok and "since its start it keeps none" in message
    assert node.files()["aof"] == OLD, "the old folder is back under its name"
    assert "Its append-only files were in their place in" in message


async def test_a_cancel_after_the_exchange_still_puts_both_back(node, stored):
    node.hang_next_start = True
    task = asyncio.create_task(_restore(stored))
    await eventually(lambda: node.hanging, watch=task)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _runs_as_before(node)


# --- a folder that is not there, or not a plain folder -----------------------


def _link_the_folder(node, tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    node.aof.rename(elsewhere)
    node.aof.symlink_to(elsewhere)


@pytest.mark.parametrize(
    ("how", "text"), [("link", "is a symbolic link"), ("mount", "is a mount point"), ("missing", "is not there")]
)
async def test_an_append_only_folder_that_a_rename_can_not_move_is_refused(node, stored, tmp_path, how, text):
    if how == "link":
        await asyncio.to_thread(_link_the_folder, node, tmp_path)
    elif how == "mount":
        node.append_dir_is_mount = True
    else:
        await asyncio.to_thread(shutil.rmtree, node.aof)

    ok, message = await _restore(stored)

    assert not ok and text in message and "Redis was not stopped" in message
    assert node.calls == []


@pytest.mark.parametrize("put_back", ["fails", "lies"])
async def test_redis_is_not_started_while_its_append_only_folder_is_missing(node, stored, put_back):
    """The swap ended between its two moves, and the way back does not bring the folder back."""
    node.aof_swap_fails, node.put_back = True, put_back

    ok, message = await _restore(stored)

    assert not ok and "start" not in node.calls and node.memory is None
    assert node.files()["aof.before-restore"] == OLD and not node.aof.exists()
    assert "Do not start Redis before its append-only files are back" in message
    assert "were in their place" not in message
    assert ("could not confirm that the append-only folder is in its place" in message) is (put_back == "lies")


async def test_the_rest_of_a_late_swap_does_not_move_the_folder_away(node, stored):
    """The line had passed its first questions when the SLM gave it up; it goes on after the way back."""
    node.swap = "after"
    ok, message = await _restore(stored)
    assert not ok and "Redis runs on the data it had before" in message
    rest = node.late_command.split(" && sudo mv -f -T -- ", 1)[1].split(" && ", 1)[1]

    done, _ = await asyncio.to_thread(node._shell, rest)

    assert not done and node.files() == BEFORE


async def test_a_cancel_while_the_working_folder_is_removed_leaves_the_restore_in_place(node, stored, monkeypatch):
    node.hang_last_cleanup = True
    log = MagicMock()
    monkeypatch.setattr(redis_restore, "logger", log)
    raised = []

    async def restore() -> None:
        try:
            await _restore(stored)
        except asyncio.CancelledError as exc:
            raised.append(exc)
            raise

    task = asyncio.create_task(restore())
    await eventually(lambda: node.hanging, watch=task)

    task.cancel()
    await asyncio.wait({task})

    [done] = raised
    assert isinstance(done, backup_jobs.RestoreDone) and "before-restore" in str(done)
    assert "keys of the backup were loaded" in str(done), "the remarks of a success go with it"

    assert node.memory == SAVED and node.files()["aof"] == SAVED
    assert node.calls.count("stop") == 1, "nothing was undone"
    assert any(call.args[0] == "Restore completed on %s" for call in log.info.call_args_list)


# --- what Redis may hold, and what the SLM's user may do ---------------------


@pytest.mark.parametrize(
    ("policy", "used", "accepted"),
    [
        ("allkeys-lru", 1_050_000, True),
        ("allkeys-lru", 1_200_000, False),
        ("noeviction", 999_000, True),
        ("noeviction", 1_050_000, False),
    ],
)
async def test_only_a_backup_clearly_above_maxmemory_is_refused(node, stored, policy, used, accepted):
    node.maxmemory, node.policy = 1_000_000, policy
    content = b"REDIS0011\xfa\x08used-mem\xc2" + used.to_bytes(4, "little") + b"\xfe\x00"
    await asyncio.to_thread(stored.write_bytes, content)

    ok, message = await _restore(stored, content)

    assert ok is accepted, message
    assert accepted or "maxmemory" in message


@pytest.mark.parametrize(
    ("setting", "text"),
    [
        ({"acl_refuses_mark": True}, "may not read and delete"),
        ({"module_settings": {"search.auth-password": "x" * 12}}, "named like a credential"),
    ],
)
async def test_what_would_only_show_later_or_to_others_is_refused_before_the_stop(node, stored, setting, text):
    for name, value in setting.items():
        setattr(node, name, value)

    ok, message = await _restore(stored)

    assert not ok and text in message and "Redis was not stopped" in message
    assert node.calls == [] and not any("x" * 12 in command for command in node.commands)


@pytest.mark.parametrize(
    "setting",
    [
        {"module_settings": {"search.auth-password": ""}},
        {"modules": '[{"name":"search","ver":1,"path":"/m.so","args":["PASSWORD",""]}]'},
    ],
)
async def test_a_credential_setting_without_a_value_is_no_reason_to_refuse(node, stored, setting):
    for name, value in setting.items():
        setattr(node, name, value)

    ok, message = await _restore(stored)

    assert ok, message
    assert not any("--search.auth-password" in command for command in node.commands)


async def test_the_folders_are_asked_about_and_exchanged_by_one_root_shell(node, stored):
    ok, message = await _restore(stored)

    assert ok, message
    line = next(c for c in node.commands if "sudo mv -f -T" in c)
    words = shlex.split(line[line.index("sudo sh -c") :])
    assert words[:3] == ["sudo", "sh", "-c"] and words[3].startswith('test -d "$1" && mv -T -- "$2" "$3"')


async def test_a_sudo_that_fails_is_not_taken_for_no_mount_point(node, stored):
    node.no_sudo = ("mountpoint -q", "call")

    ok, message = await _restore(stored)

    assert not ok and "did not say whether" in message and "is a mount point" in message
    assert node.calls == []
