# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The data migration moves nothing unasked, and leaves what is at a target (#24401).

``place_migrated_files.sh`` is run for real on temporary folders; the playbook's gates are evaluated with Jinja. Also
here: the time that names a run's copies is taken when it runs. No host is involved.
"""

from __future__ import annotations

import getpass
import grp
import os

import pytest
from repo_tests._ansible_tasks import eval_when, load_tasks, named
from repo_tests._redis_dump_harness import _ACCESS_BACKUP, _ANSIBLE, _MIGRATION, _SH, _program, _run

pytestmark = pytest.mark.skipif(_SH is None, reason="sh is required")

_PLACE = _ANSIBLE / "_shared" / "files" / "place_migrated_files.sh"


def _tree(root, files: dict) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _place(tmp_path, replace: str = "no"):
    """Move ``arrived`` into ``target``, both under *tmp_path*."""
    argv = [
        str(_SH),
        str(_PLACE),
        f"--from={tmp_path / 'arrived'}",
        f"--to={tmp_path / 'target'}",
        f"--owner={getpass.getuser()}",
        f"--group={grp.getgrgid(os.getgid()).gr_name}",
        f"--replace={replace}",
        "--stamp=run1",
    ]
    return _run(argv, tmp_path)


def _both(tmp_path) -> None:
    _tree(tmp_path / "target", {"a.txt": "here", ".env.base": "here"})
    _tree(tmp_path / "arrived", {"a.txt": "old setup", ".env.base": "old setup", "sub/new file": "old setup"})


def test_a_file_at_the_target_stays_and_is_named(tmp_path):
    _both(tmp_path)

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "target" / "a.txt").read_text(encoding="utf-8") == "here"
    assert f"left as it was: {tmp_path / 'target' / 'a.txt'}" in done.stdout
    assert (tmp_path / "target" / "sub" / "new file").read_text(encoding="utf-8") == "old setup"
    assert "moved 1 files" in done.stdout
    assert (tmp_path / "arrived" / "a.txt").is_file(), "what was not moved stays where it arrived"


def test_replacing_keeps_the_old_file_and_never_touches_an_env_file(tmp_path):
    _both(tmp_path)

    done = _place(tmp_path, replace="yes")

    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "target" / "a.txt").read_text(encoding="utf-8") == "old setup"
    assert (tmp_path / "target" / "a.txt.before-migration-run1").read_text(encoding="utf-8") == "here"
    assert (tmp_path / "target" / ".env.base").read_text(encoding="utf-8") == "here"


def test_replacing_never_writes_over_an_earlier_copy(tmp_path):
    _both(tmp_path)
    _tree(tmp_path / "target", {"a.txt.before-migration-run1": "earlier"})

    done = _place(tmp_path, replace="yes")

    assert done.returncode != 0
    assert (tmp_path / "target" / "a.txt.before-migration-run1").read_text(encoding="utf-8") == "earlier"
    assert (tmp_path / "target" / "a.txt").read_text(encoding="utf-8") == "here"


def _read(root) -> dict:
    """Every file under *root* with its text. Not a tree-wide guard, so no reach to declare."""
    found = {}
    for entry in os.scandir(root):
        if entry.is_dir():
            found.update({f"{entry.name}/{name}": text for name, text in _read(root / entry.name).items()})
        else:
            found[entry.name] = (root / entry.name).read_text(encoding="utf-8")
    return found


def test_a_database_that_stays_gets_none_of_the_old_sidecars(tmp_path):
    _tree(tmp_path / "target", {"x.db": "live"})
    _tree(tmp_path / "arrived", {"x.db": "old", "x.db-wal": "old", "x.db-shm": "old", "x.db-journal": "old"})

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {"x.db": "live"}
    assert "moved 0 files" in done.stdout


@pytest.mark.parametrize("arrived", [{"x.db": "old"}, {"x.db-wal": "old"}])
def test_a_sidecar_without_its_database_occupies_the_group(tmp_path, arrived):
    _tree(tmp_path / "target", {"x.db-wal": "live"})
    _tree(tmp_path / "arrived", arrived)

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {"x.db-wal": "live"}
    if "x.db" in arrived:  # nothing is at the database's own name: the line says what occupies its group
        assert f"its group is occupied by {tmp_path / 'target' / 'x.db-wal'}: x.db" in done.stdout
        assert "left as it was: " not in done.stdout
    else:
        assert f"left as it was: {tmp_path / 'target' / 'x.db-wal'}" in done.stdout


def test_a_replaced_database_takes_its_sidecars_with_it(tmp_path):
    _tree(tmp_path / "target", {"x.db": "live", "x.db-wal": "live wal", "x.db-shm": "live shm"})
    _tree(tmp_path / "arrived", {"x.db": "old", "x.db-journal": "old journal"})

    done = _place(tmp_path, replace="yes")

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {
        "x.db": "old",
        "x.db-journal": "old journal",
        "x.db.before-migration-run1": "live",
        "x.db.before-migration-run1-wal": "live wal",
        "x.db.before-migration-run1-shm": "live shm",
    }


def test_a_sidecar_alone_never_replaces_anything(tmp_path):
    _tree(tmp_path / "target", {"x.db": "live", "x.db-wal": "live wal"})
    _tree(tmp_path / "arrived", {"x.db-wal": "old"})

    done = _place(tmp_path, replace="yes")

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {"x.db": "live", "x.db-wal": "live wal"}


def test_a_database_and_its_sidecars_move_together_into_an_empty_target(tmp_path):
    files = {"sub/x.db": "old", "sub/x.db-wal": "old wal", "sub/x.db-shm": "old shm"}
    _tree(tmp_path / "arrived", files)

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == files
    assert "moved 3 files" in done.stdout


def _mv_that_fails_on(tmp_path, path) -> None:
    """A stand-in ``mv``, first on the script's PATH, which stops the run at *path*."""
    _program(tmp_path, "mv", f'[ "$1" != "{path}" ] || exit 1\ncommand -p mv "$@"')


def test_a_stop_half_way_never_leaves_a_database_without_its_log(tmp_path):
    _tree(tmp_path / "arrived", {"x.db": "old", "x.db-wal": "old wal"})
    _mv_that_fails_on(tmp_path, tmp_path / "arrived" / "x.db")

    done = _place(tmp_path)

    assert done.returncode != 0
    assert _read(tmp_path / "target") == {"x.db-wal": "old wal"}


def test_a_stop_while_setting_aside_puts_no_new_database_beside_an_old_log(tmp_path):
    _tree(tmp_path / "target", {"x.db": "live", "x.db-wal": "live wal"})
    _tree(tmp_path / "arrived", {"x.db": "old"})
    _mv_that_fails_on(tmp_path, tmp_path / "target" / "x.db-wal")

    done = _place(tmp_path, replace="yes")

    assert done.returncode != 0
    assert _read(tmp_path / "target") == {"x.db.before-migration-run1": "live", "x.db-wal": "live wal"}


def test_a_name_with_a_line_break_is_left_and_the_rest_is_moved(tmp_path):
    _tree(tmp_path / "arrived", {"two\nlines": "old", "dir\nbroken/inside": "old", "fine": "old"})

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {"fine": "old"}
    assert "its name has a line break" in done.stdout and "two?lines" in done.stdout
    assert (tmp_path / "arrived" / "two\nlines").is_file()


def test_a_file_where_a_folder_would_be_is_left_and_the_rest_is_moved(tmp_path):
    _tree(tmp_path / "target", {"sub": "a file here"})
    _tree(tmp_path / "arrived", {"sub/deep/inside": "old", "fine": "old"})

    done = _place(tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _read(tmp_path / "target") == {"sub": "a file here", "fine": "old"}
    assert "a file is where its folder would be: sub/deep/inside" in done.stdout
    assert (tmp_path / "arrived" / "sub" / "deep" / "inside").is_file()


def _trees() -> dict:
    found = {}
    for play in load_tasks(_MIGRATION):
        for task in play["tasks"]:
            if str(task.get("include_tasks", "")).endswith("place_migrated_tree.yml"):
                found[task["vars"]["migration_what"]] = task["vars"]
    return found


def test_settings_are_never_replaced_and_the_rest_only_when_asked():
    trees = _trees()

    assert set(trees) == {"models", "configuration", "data", "logs"}
    assert trees["configuration"]["migration_replace"] == "no"
    assert all("migration_replace_target_files" in trees[name]["migration_replace"] for name in ("data", "logs"))


def test_no_owner_of_a_whole_target_tree_is_changed():
    for play in load_tasks(_MIGRATION):
        if play["hosts"] in ("aiml", "backend"):
            assert not [task for task in play["tasks"] if "file" in task and task["file"].get("recurse")]


def _gates() -> list[str]:
    """The ``when`` that ends each play early."""
    gates = []
    for play in load_tasks(_MIGRATION):
        (gate,) = [task for task in play["pre_tasks"] if task.get("meta") == "end_play"]
        gates.append(gate["when"])
    return gates


def test_a_deployment_moves_nothing_unless_asked():
    full = load_tasks(_ANSIBLE / "playbooks" / "deploy-full.yml")
    (phase,) = [entry for entry in full if entry.get("import_playbook") == "data-migration.yml"]
    assert "migrate_docker_data | default(false)" in phase["vars"]["migration_off"]
    hostvars = {"db": {}}

    for gate in _gates():  # every play, the export included
        assert eval_when(gate, migration_off="True", hostvars=hostvars, groups={"database": ["db"]})
        assert not eval_when(gate, hostvars=hostvars, groups={"database": ["db"]})


def test_a_refused_import_moves_nothing_else():
    hostvars = {"db": {"migration_redis_refusal": "it holds data"}}
    gates = [gate for gate in _gates() if "migration_redis_refusal" in gate]

    assert len(gates) == 3, "models, settings and data, validation"
    assert all(eval_when(gate, hostvars=hostvars, groups={"database": ["db"]}) for gate in gates)


@pytest.mark.parametrize(
    "path",
    [
        _MIGRATION,
        _ACCESS_BACKUP,
        _ANSIBLE / "backup-node-data.yml",
        _ANSIBLE / "_shared" / "tasks" / "import_redis_dump.yml",
    ],
    ids=lambda path: path.name,
)
def test_no_copy_is_named_by_a_cached_date(path):
    """``ansible.cfg`` caches facts for a day, so a date from them repeats in a second run."""
    text = path.read_text(encoding="utf-8")

    assert "date_time'].epoch" not in text and "date_time'].iso8601_basic_short" not in text


def test_the_run_id_and_the_backup_time_are_taken_when_the_run_happens():
    export = load_tasks(_MIGRATION)[0]
    access = named(load_tasks(_ACCESS_BACKUP), "Get current timestamp")
    (node,) = load_tasks(_ANSIBLE / "backup-node-data.yml")

    assert "now(" in named(export["pre_tasks"], "Give this run its ID")["set_fact"]["migration_timestamp"]
    assert "now(" in access["set_fact"]["backup_timestamp"]
    assert "now(" in named(node["tasks"], "Give this backup its time")["set_fact"]["backup_timestamp"]
    assert "Fail when the migration backup directory is already there" in str(export["pre_tasks"])
