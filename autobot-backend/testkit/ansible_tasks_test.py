# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The canonical Ansible task walker follows includes safely and stays inside the role (#20505)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from testkit.ansible_tasks import (
    child_lists,
    included_file,
    leaf_tasks,
    role_tasks,
    templated_includes,
    walk_tasks,
    walk_with_ancestors,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _names(tasks: list[dict]) -> list:
    return [t.get("name") for t in tasks]


def test_included_file_reads_string_and_mapping_forms() -> None:
    assert included_file({"include_tasks": "a.yml"}) == "a.yml"
    assert included_file({"ansible.builtin.import_tasks": {"file": "b.yml"}}) == "b.yml"
    assert included_file({"name": "plain", "command": "id"}) is None


@pytest.mark.parametrize("value", [["a.yml"], {"apply": {"tags": "x"}}], ids=["list", "mapping-without-file"])
def test_an_include_that_names_no_file_is_an_error(value) -> None:
    with pytest.raises(ValueError, match="names no task file"):
        included_file({"include_tasks": value})


def test_role_tasks_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="file under test is missing"):
        role_tasks(tmp_path / "absent.yml", tmp_path)


def test_a_templated_mapping_include_is_reported_not_followed(tmp_path: Path) -> None:
    role = tmp_path / "role" / "tasks"
    _write(role / "main.yml", '- include_tasks:\n    file: "{{ item }}.yml"\n')
    assert templated_includes(role_tasks(role / "main.yml", role)) == ["{{ item }}.yml"]


def test_walk_tasks_descends_blocks_and_play_sections() -> None:
    plays = yaml.safe_load(
        "- pre_tasks:\n    - name: p\n  tasks:\n    - block:\n        - name: b\n      rescue:\n        - name: r\n"
        "      always:\n        - name: a\n"
    )
    assert {"p", "b", "r", "a"} <= set(_names(list(walk_tasks(plays))))


def test_walk_tasks_reads_handlers_only_when_asked() -> None:
    play = {"tasks": [{"name": "t"}], "handlers": [{"name": "h"}]}
    assert _names(list(walk_tasks(play))) == [None, "t"]
    assert _names(list(walk_tasks(play, handlers=True))) == [None, "t", "h"]
    assert list(child_lists(play)) == [play["tasks"]]


def test_walk_tasks_can_leave_out_the_rescue() -> None:
    block = {"name": "b", "block": [{"name": "in"}], "rescue": [{"name": "r"}], "always": [{"name": "a"}]}
    assert _names(list(walk_tasks([block]))) == ["b", "in", "r", "a"]
    assert _names(list(walk_tasks([block], rescue=False))) == ["b", "in", "a"]


def test_a_task_comes_with_the_plays_and_blocks_around_it() -> None:
    inner = {"name": "inner"}
    block = {"name": "block", "block": [inner]}
    play = {"name": "play", "tasks": [block]}
    assert dict((t["name"], _names(list(above))) for t, above in walk_with_ancestors([play])) == {
        "play": [],
        "block": ["play"],
        "inner": ["play", "block"],
    }


def test_leaf_tasks_inherit_become_from_blocks() -> None:
    tasks = yaml.safe_load("- become: true\n  block:\n    - name: inner\n- name: bare\n")
    assert list(leaf_tasks(tasks)) == [("inner", True), ("bare", False)]


def test_role_tasks_follows_nested_includes_and_both_forms(tmp_path: Path) -> None:
    role = tmp_path / "role" / "tasks"
    _write(role / "inner.yml", '- name: "inner"\n')
    _write(role / "mapped.yml", '- name: "mapped"\n')
    _write(
        role / "main.yml",
        "- block:\n    - ansible.builtin.include_tasks: inner.yml\n"
        "- ansible.builtin.include_tasks:\n    file: mapped.yml\n",
    )
    assert {"inner", "mapped"} <= set(_names(role_tasks(role / "main.yml", role)))


def test_role_tasks_skips_includes_outside_the_role(tmp_path: Path) -> None:
    role = tmp_path / "role" / "tasks"
    _write(tmp_path / "shared" / "outside.yml", '- name: "outside"\n')
    _write(role / "main.yml", "- ansible.builtin.include_tasks: ../../shared/outside.yml\n")
    assert "outside" not in _names(role_tasks(role / "main.yml", role))


def test_role_tasks_terminates_on_an_include_cycle(tmp_path: Path) -> None:
    role = tmp_path / "role" / "tasks"
    _write(role / "a.yml", '- name: "a"\n- include_tasks: b.yml\n')
    _write(role / "b.yml", '- name: "b"\n- include_tasks: a.yml\n')
    names = _names(role_tasks(role / "a.yml", role))
    assert names.count("a") == 1 and names.count("b") == 1


def test_templated_includes_are_reported_not_followed(tmp_path: Path) -> None:
    role = tmp_path / "role" / "tasks"
    _write(role / "main.yml", '- include_tasks: "{{ item }}.yml"\n')
    tasks = role_tasks(role / "main.yml", role)
    assert templated_includes(tasks) == ["{{ item }}.yml"]
