# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24151: the playbooks' tasks and conditions, pruning and the space check, and reading the backend's ``.env``."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import jinja2
import pytest
import yaml
from repo_tests._transcriber_store_24151 import FILES, ansible_file_text, folder_entries, names, tasks, tool

_OLD = time.time() - 40 * 86400


def _folders(tmp_path: Path, *spec: tuple[str, bool]) -> Path:
    for name, complete in spec:
        (tmp_path / name).mkdir()
        if complete:
            (tmp_path / name / "BACKUP.COMPLETE").write_text("x", encoding="utf-8")
        os.utime(tmp_path / name, (_OLD, _OLD))
    return tmp_path


def test_a_folder_goes_only_when_two_newer_complete_ones_exist(tmp_path: Path) -> None:
    spec = [("web-1", True), ("web-2", False), ("web-3", True), ("web-4", False), ("web-5", True), ("web-6", False)]
    node_backups = _folders(tmp_path, *spec)
    tool_ = _retention()
    tool_.prune_node_backups(node_backups, "web", 30, 2)
    assert folder_entries(node_backups) == ["web-3", "web-4", "web-5", "web-6"]


def test_the_last_complete_ones_and_another_node_are_never_removed(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, ("web-1", True), ("web-2", False), ("web-2-1", True), ("web-2-2", True))
    _retention().prune_node_backups(node_backups, "web", 30, 2)
    assert folder_entries(node_backups) == ["web-1", "web-2", "web-2-1", "web-2-2"]
    with pytest.raises(ValueError):
        _retention().prune_node_backups(node_backups, "web", 30, 0)


def _disk_with(monkeypatch, free: int) -> None:
    monkeypatch.setattr(_retention(), "_free", lambda folder: (free, free))


def _space(tmp_path: Path, *more: str) -> int:
    margins = ["--min-free-gb=0", "--buffer-percent=0", f"--backup-dir={tmp_path / 'backups'}"]
    return _retention().main(["space", *margins, *more])


def test_short_space_says_how_to_recover(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "data").write_bytes(b"x" * 100)
    sources = [tmp_path / "data", tmp_path / "absent"]
    _disk_with(monkeypatch, 99)
    with pytest.raises(ValueError, match="Nothing was copied. To recover"):
        _retention().check_space(tmp_path / "backups", sources, 0, 0, uncompressed=100)
    _disk_with(monkeypatch, 100)
    assert _retention().check_space(tmp_path / "backups", sources, 0, 0, uncompressed=100).startswith("SPACE:")


def test_a_nested_or_linked_store_is_counted_once(tmp_path: Path, monkeypatch) -> None:
    data, store = tmp_path / "data", tmp_path / "data" / "transcriber"
    store.mkdir(parents=True)
    (store / "a.wav").write_bytes(b"x" * 100)
    (tmp_path / "linked").symlink_to(store)
    _disk_with(monkeypatch, 150)
    sources = [store, data, tmp_path / "linked", data]
    assert _retention().check_space(tmp_path, sources, 0, 0).startswith("SPACE:")


def test_a_backup_that_only_fits_compressed_goes_on_with_a_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "metrics").write_bytes(b"x" * 1000)  # reaches the backup only in an archive
    _disk_with(monkeypatch, 500)
    assert _space(tmp_path, str(tmp_path / "data")) == 0
    said = capsys.readouterr().out
    assert said.startswith("WARNING: the backup may not fit") and len(said.splitlines()) == 1


@pytest.mark.parametrize(
    ("option", "name"),
    [("--store", "a.wav"), ("--sqlite-root", "app.db"), ("--plain-file", "appendonly.aof")],
)
def test_what_is_copied_uncompressed_and_does_not_fit_is_refused(
    tmp_path: Path, monkeypatch, capsys, option: str, name: str
) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / name).write_bytes(b"x" * 1000)
    given = tmp_path / "data" / name if option == "--plain-file" else tmp_path / "data"
    _disk_with(monkeypatch, 500)
    assert _space(tmp_path, f"{option}={given}") == 1
    assert "copied without compression" in capsys.readouterr().out


def test_databases_of_one_name_are_each_counted_and_another_steps_are_not(tmp_path: Path) -> None:
    for name, size in [("one/app.db", 100), ("two/app.db", 70), ("one/other.db", 50), ("one/transcriber.db", 900)]:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"x" * size)
    roots = [tmp_path / "one", tmp_path / "two"]
    assert _retention()._flat_copy_bytes(roots, [], []) == 220
    assert _retention()._flat_copy_bytes(roots, [], [str(tmp_path / "one" / "other.db")]) == 170


def test_the_playbook_names_what_is_uncompressed_and_says_a_warning_as_one_message() -> None:
    playbook = tasks("backup-node-data.yml")
    argv = playbook["Check the space for all parts before writing"]["ansible.builtin.command"]["argv"]
    for option in ("--store=", "--sqlite-root=", "--plain-file=", "--not-plain="):
        assert option in argv
    assert "backup_space.stdout |" in playbook["Report the space check"]["ansible.builtin.debug"]["msg"]


def _retention():
    tool("common")  # puts the folder of the tools on the path
    import node_backup_folders

    return node_backup_folders


def test_pruning_and_the_space_check_come_before_anything_is_written() -> None:
    order = names("backup-node-data.yml")
    assert order.index("Prune backups older than retention period") < order.index(
        "Check the space for all parts before writing"
    )
    assert order.index("Check the space for all parts before writing") < order.index("Create backup directory")
    assert order.index("Back up the transcriber store") < order.index("Find SQLite databases")


def test_a_part_that_failed_keeps_the_backup_from_being_complete() -> None:
    playbook = tasks("backup-node-data.yml")
    failed = playbook["Name the parts that did not succeed"]["ansible.builtin.set_fact"]["backup_failed_parts"]
    for task, register in [
        ("Create Prometheus snapshot", "prom_snapshot"),
        ("Take a new Redis snapshot", "redis_save"),
        ("Copy the append-only file", "redis_copy"),
        ("Backup configuration directories", "config_archives"),
        ("Backup TLS certificates", "tls_archive"),
        ("Tar LLM models (may take a while!)", "llm_backup_task"),
    ]:
        assert playbook[task]["register"] == register and register in failed
    assert "transcriber_suspect" in failed and "pg_backup.rc" in failed
    assert playbook["Mark the backup complete"]["when"] == "backup_failed_parts | length == 0"
    assert playbook["Fail when something of the transcriber's data may be lost"]["when"] == "transcriber_suspect"


def test_a_restore_fails_unless_the_backup_has_data_or_records_none() -> None:
    playbook = tasks("restore-transcriber-store.yml")
    assert "ansible.builtin.fail" in playbook["Refuse a backup_path that is no backup folder"]
    refused = playbook["Refuse a backup without a transcriber part"]
    assert "ansible.builtin.fail" in refused
    assert refused["when"] == [
        "not transcriber_in_backup.results[1].stat.exists",
        "not transcriber_in_backup.results[2].stat.exists",
    ]
    assert "ansible.builtin.debug" in playbook["Say that this backup holds no transcriber data"]


def test_verification_fails_on_a_suspect_or_silent_backup() -> None:
    playbook = tasks("verify-backup-restore.yml")
    silent = playbook["Fail a backup that does not say what became of the transcriber"]
    assert "ansible.builtin.fail" in silent and "allow_no_transcriber_part" in silent["when"][-1]
    suspect = playbook["Fail a backup that holds less of the transcriber's data than expected"]
    assert suspect["when"] == "transcriber_part.results[3].stat.exists"


def test_the_services_come_back_only_when_the_store_is_whole() -> None:
    playbook = tasks("restore-transcriber-store.yml")
    order = names("restore-transcriber-store.yml")
    checked = order.index("Check the backup and the destinations before anything is stopped")
    assert checked < order.index("Stop the services that use the store")
    start = playbook["Start the services again, only when the store is whole"]
    assert start["when"][0] == "transcriber_state.stdout == 'WHOLE'"  # a state that cannot be read starts nothing
    closed = playbook["Close the record when no staged copy is waiting"]
    assert closed["when"] == "transcriber_state.stdout == 'WHOLE'"
    assert playbook["See whether the store is whole"]["failed_when"] is False


def test_the_record_is_deleted_only_after_the_services_started() -> None:
    order = names("restore-transcriber-store.yml")
    started = order.index("Start the services again, only when the store is whole")
    assert order.index("See whether the store is whole") < started
    assert started < order.index("Close the record when no staged copy is waiting")
    playbook = tasks("restore-transcriber-store.yml")
    for name, task in playbook.items():
        argv = str(task.get("ansible.builtin.command", {}).get("argv", ""))
        assert ("'close'" in argv) is (name == "Close the record when no staged copy is waiting")


def test_the_defaults_have_one_home() -> None:
    shared = yaml.safe_load(ansible_file_text("_shared/vars/transcriber_store.yml"))
    assert "default(10)" in shared["transcriber_min_free_gb"]
    assert "default(20)" in shared["transcriber_buffer_percent"]
    for name in ("backup-node-data.yml", "restore-transcriber-store.yml", "verify-backup-restore.yml"):
        play = yaml.safe_load(ansible_file_text(name))[0]
        assert "_shared/vars/transcriber_store.yml" in play["vars_files"]
        assert "transcriber_min_free_gb" not in play.get("vars", {})


def test_no_shell_reads_the_env_file() -> None:
    run = tasks("_shared/tasks/transcriber_store_locate.yml")["Transcriber store | Run the locator as the service user"]
    assert "ansible.builtin.command" in run and "ansible.builtin.shell" not in run
    assert run["check_mode"] is False


def test_the_env_file_is_read_as_systemd_reads_it() -> None:
    tool("common")
    import transcriber_store_locate as locate

    env_file = (
        '# comment\n; another \\\nstill a comment=1\nA=plain value  \nB="two  \\"words\\" \\n $HOME"\n'
        "C='$(touch x) \\'\n  D = spaced\nE=one\\\ntwo\nnot an assignment\nexport F=1\nG=a \"b\"\n"
    )
    assert locate.read_env_file(env_file) == {
        "A": "plain value",
        "B": 'two  "words" \\n $HOME',
        "C": "$(touch x) \\",
        "D": "spaced",
        "E": "onetwo",
        "G": 'a "b"',
    }


def test_a_missing_env_file_fails_without_a_traceback(tmp_path: Path) -> None:
    command = [sys.executable, str(FILES / "transcriber_store_locate.py")]
    run = subprocess.run(command, cwd=tmp_path, capture_output=True, encoding="utf-8", check=False, timeout=60)
    assert run.returncode == 1 and ".env cannot be read" in run.stdout and not run.stderr


def test_a_check_run_copies_and_restores_nothing() -> None:
    assert tasks("_shared/tasks/transcriber_store_backup.yml")["Transcriber store | Copy it"]["when"] == (
        "not ansible_check_mode"
    )
    assert "not ansible_check_mode" in tasks("restore-transcriber-store.yml")["Restore"]["when"]
    verification = tasks("verify-backup-restore.yml")["Verify the transcriber's database and recordings"]
    assert "not ansible_check_mode" in verification["when"]


def test_the_checksums_cover_folders_and_a_database_is_never_copied_as_a_file() -> None:
    playbook = tasks("backup-node-data.yml")
    assert "find . -type f" in playbook["Generate checksums for all backup files"]["ansible.builtin.shell"]
    # also when the store could not be located
    assert "'/transcriber[.]db$'" in playbook["Backup SQLite databases"]["loop"]


def _refers_to_itself(variables: dict) -> list[str]:
    """The variables whose value reads their own name, which Ansible cannot resolve."""
    found = []
    for name, value in variables.items():
        expressions = re.findall(r"\{[{%](.*?)[%}]\}", str(value), re.DOTALL)
        read = " ".join(re.sub(r"'[^']*'|\"[^\"]*\"", "", expression) for expression in expressions)
        if re.search(rf"(?<![.\w]){re.escape(name)}(?!\w)", read):  # not a literal, not an attribute
            found.append(name)
    return found


def test_the_self_reference_check_sees_one() -> None:
    control = {
        "backup_dir": "{{ backup_dir | default('/x') }}",
        "mandatory": "{{ mandatory | mandatory }}",
        "base_dir": "{{ autobot.base_dir }}/backups",
        "include_models": "{{ lookup('env', 'include_models') }}",
        "plain": "plain",
    }
    assert _refers_to_itself(control) == ["backup_dir", "mandatory"]


@pytest.mark.parametrize("name", ["backup-node-data.yml", "restore-transcriber-store.yml", "verify-backup-restore.yml"])
def test_no_play_variable_refers_to_itself(name: str) -> None:
    for play in yaml.safe_load(ansible_file_text(name)):
        assert _refers_to_itself(play.get("vars", {})) == []
        for listed in play.get("vars_files", []):
            assert _refers_to_itself(yaml.safe_load(ansible_file_text(listed))) == []


def test_the_models_archive_is_awaited() -> None:
    archive = tasks("backup-node-data.yml")["Tar LLM models (may take a while!)"]
    assert archive["poll"] > 0 and archive["async"] > archive["poll"]


def test_the_record_folder_has_one_home() -> None:
    shared = yaml.safe_load(ansible_file_text("inventory/group_vars/all.yml"))
    assert not shared["restore_record_dir"].startswith((shared["autobot"]["base_dir"] + "/", "/tmp/"))
    record = yaml.safe_load(ansible_file_text("restore-transcriber-store.yml"))[0]["vars"]["transcriber_record"]
    assert record == "{{ restore_record_dir }}/record.json"


def test_the_space_estimate_can_be_lowered_or_skipped(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "data").write_bytes(b"x" * 100)
    sources = [tmp_path / "data"]
    _disk_with(monkeypatch, 60)
    assert "backup_space_estimate_percent" in _retention().check_space(tmp_path, sources, 0, 0)
    assert _retention().check_space(tmp_path, sources, 0, 0, 50).startswith("SPACE:")
    assert "not checked" in _retention().check_space(tmp_path, sources, 0, 0, 0, uncompressed=100)


def test_the_run_says_what_keeps_old_backups_from_being_pruned(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, ("web-1", True), ("web-2", False))
    (node_backups / "web-2" / "BACKUP.INCOMPLETE").write_text("redis save\n", encoding="utf-8")
    os.utime(node_backups / "web-2", (_OLD, _OLD))
    message = _retention().prune_node_backups(node_backups, "web", 30, 2)
    assert "NOT PRUNED: 2 backup(s)" in message and "web-2 failed in: redis save" in message
    (node_backups / "web-2" / "BACKUP.INCOMPLETE").rename(node_backups / "web-2" / "BACKUP.COMPLETE")
    assert "NOT PRUNED" not in _retention().prune_node_backups(node_backups, "web", 30, 2)


def test_the_summary_does_not_tick_a_failed_part() -> None:
    summary = tasks("backup-node-data.yml")["Display backup summary"]["ansible.builtin.debug"]["msg"]
    for part in ("postgresql", "configuration", "tls certificates", "prometheus snapshot", "redis save"):
        assert f"'{part}' in backup_failed_parts" in summary


def test_verification_says_when_the_completeness_mark_is_absent() -> None:
    playbook = tasks("verify-backup-restore.yml")
    assert playbook["Look for the completeness mark"]["ansible.builtin.stat"]["path"].endswith("/BACKUP.COMPLETE")
    assert "ABSENT" in playbook["Restore-verification summary"]["ansible.builtin.debug"]["msg"]


def _listed(folder: Path, held: list[str], lacking: list[str]) -> None:
    part = {"source": "/store", "files": {name: {} for name in held}}
    (folder / "transcriber").mkdir()
    listing = {"parts": [part], "missing_recordings": [f"/store/{name}" for name in lacking]}
    (folder / "transcriber" / "store.json").write_text(json.dumps(listing), encoding="utf-8")
    os.utime(folder, (_OLD, _OLD))


def test_a_backup_that_holds_what_newer_ones_lack_is_kept_and_named(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, *[(f"web-{number}", True) for number in range(1, 7)])
    for number in (1, 2, 3):
        _listed(node_backups / f"web-{number}", ["a.wav", "b.wav"], [])
    for number in (4, 5, 6):
        _listed(node_backups / f"web-{number}", ["b.wav"], ["a.wav"])
    message = _retention().prune_node_backups(node_backups, "web", 30, 2)
    # web-1 is covered by web-2 and web-3; web-4 by the two after it, which hold no less.
    assert folder_entries(node_backups) == ["web-2", "web-3", "web-5", "web-6"]
    assert "WARNING: kept past retention: web-3, web-2" in message


def test_the_last_backup_with_every_recording_is_never_pruned(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, ("web-1", True), ("web-2", True), ("web-3", True))
    _listed(node_backups / "web-1", ["a.wav"], [])
    for number in (2, 3):
        _listed(node_backups / f"web-{number}", ["a.wav"], ["new.wav"])
    _retention().prune_node_backups(node_backups, "web", 30, 2)
    assert folder_entries(node_backups) == ["web-1", "web-2", "web-3"]


def test_a_folder_with_both_marks_is_not_complete(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, ("web-1", True), ("web-2", True), ("web-3", True))
    (node_backups / "web-3" / "BACKUP.INCOMPLETE").write_text("redis save", encoding="utf-8")
    os.utime(node_backups / "web-3", (_OLD, _OLD))
    _retention().prune_node_backups(node_backups, "web", 30, 2)
    assert folder_entries(node_backups) == ["web-1", "web-2", "web-3"]


def test_a_run_has_a_folder_of_its_own_and_a_database_keeps_its_place() -> None:
    playbook = tasks("backup-node-data.yml")
    made = playbook["Create backup directory"]["ansible.builtin.command"]["argv"]
    assert made == ["mkdir", "-m", "0750", "{{ backup_path }}"]
    dest = playbook["Backup SQLite databases"]["ansible.builtin.copy"]["dest"]
    assert dest == "{{ backup_path }}/sqlite/{{ item.path | relpath(autobot.base_dir) }}"


def test_a_backend_that_cannot_be_asked_is_not_a_host_without_one() -> None:
    locate = tasks("_shared/tasks/transcriber_store_locate.yml")
    looked = locate["Transcriber store | Look for a backend on a host without its code"]["loop"]
    for trace in ("/.env", "/venv", "autobot-backend.service"):
        assert any(path.endswith(trace) for path in looked)
    assert (
        "could not be located"
        in locate["Transcriber store | Fail when the store cannot be located"]["ansible.builtin.fail"]["msg"]
    )


def test_each_run_asks_the_node_for_its_time() -> None:
    play = yaml.safe_load(ansible_file_text("backup-node-data.yml"))[0]
    asked = play["tasks"][0]
    assert asked["name"] == "Take the time of this run" and "pre_tasks" not in play and "roles" not in play
    assert asked["register"] == "backup_clock" and asked["check_mode"] is False
    variables = yaml.safe_load(ansible_file_text("backup-node-data.yml"))[0]["vars"]
    assert "backup_clock" in variables["backup_timestamp"]
    assert "date_time" not in ansible_file_text("backup-node-data.yml")  # a cached fact names an earlier run's folder


def test_the_space_check_renders_when_the_store_was_not_located() -> None:
    argv = tasks("backup-node-data.yml")["Check the space for all parts before writing"]["ansible.builtin.command"]
    env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)  # noqa: S701 - not markup
    env.filters["bool"] = bool
    env.filters["regex_replace"] = lambda value, pattern, new: re.sub(pattern, new, value)
    expression = argv["argv"].strip().removeprefix("{{").removesuffix("}}")
    known = dict.fromkeys(["backup_dir", "backup_chromadb_dir", "node_cert_dir"], "/x")
    known.update(dict.fromkeys(["transcriber_min_free_gb", "transcriber_buffer_percent"], 1))
    template = env.from_string("{{ (" + expression + ") | tojson }}")
    said = json.loads(
        template.render(**known, space_estimate_percent=100, include_models=False, autobot={"base_dir": "/x"})
    )
    assert "space" in said and not any(item.startswith("--store=") for item in said)


def test_a_moved_store_does_not_let_the_only_copy_go(tmp_path: Path) -> None:
    node_backups = _folders(tmp_path, ("web-1", True), ("web-2", True), ("web-3", True), ("web-4", True))
    _listed(node_backups / "web-1", ["a.wav"], [])
    for number in (2, 3, 4):
        _listed(node_backups / f"web-{number}", [], [])
        listing = {"parts": [], "missing_recordings": ["/moved/a.wav"]}
        (node_backups / f"web-{number}" / "transcriber" / "store.json").write_text(json.dumps(listing), "utf-8")
        os.utime(node_backups / f"web-{number}", (_OLD, _OLD))
    _retention().prune_node_backups(node_backups, "web", 30, 2)
    assert "web-1" in folder_entries(node_backups)
