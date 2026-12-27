# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A run limited to some tags cannot stop the backend without starting it again (#17741).

`roles/backend` stops the service before it writes the environment file and starts it over a thousand lines
later. Ansible selects tasks by tag, and its `always:` part covers a task that fails, not one that is left out.
"""

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from testkit.ansible_tasks import BLOCK_KEYS, walk_tasks  # noqa: E402

_TASKS = Path(__file__).resolve().parents[1] / "ansible/roles/backend/tasks/main.yml"
_STOP = "Backend | Stop service before env update (MVA-1633)"
_START = "Backend | Start service after env update (MVA-1633)"
_GUARD = "Backend | Always-restart guard so backend can't be left dead (#12139)"


def _with_tags(tasks: list, inherited: frozenset = frozenset()):
    """Every task with the tags it is selected by, those of the blocks around it included."""
    for task in tasks:
        tags = inherited | set(task.get("tags") or [])
        yield task, tags
        for part in BLOCK_KEYS:
            yield from _with_tags(task.get(part) or [], tags)


def _tags(tasks: list, name: str, state: str) -> set[str]:
    found = [(task, tags) for task, tags in _with_tags(tasks) if task.get("name") == name]
    assert len(found) == 1, f"expected one task named {name!r}, found {len(found)}"
    ((task, tags),) = found
    assert task["ansible.builtin.systemd"]["state"] == state
    return set(tags)


def _check(tasks: list) -> None:
    stop = _tags(tasks, _STOP, "stopped")
    assert stop, "without tags of its own the comparison says nothing"
    for name in (_START, _GUARD):
        assert _tags(tasks, name, "started") == stop, f"{name!r} is not selected by the same tags as the stop"


def _role() -> list:
    return yaml.safe_load(_TASKS.read_text(encoding="utf-8"))


def test_the_stop_and_both_starts_have_the_same_tags() -> None:
    _check(_role())


@pytest.mark.parametrize("name", [_STOP, _START, _GUARD])
def test_a_tag_on_one_of_them_only_is_noticed(name) -> None:
    tasks = _role()
    (task,) = [task for task in walk_tasks(tasks) if task.get("name") == name]
    task["tags"] = [*task["tags"], "one-more"]
    with pytest.raises(AssertionError, match="not selected by the same tags"):
        _check(tasks)


def test_a_tag_on_the_block_around_one_of_them_is_noticed() -> None:
    systemd = {_STOP: "stopped", _START: "started", _GUARD: "started"}
    stop, start, guard = (
        {"name": name, "tags": ["config"], "ansible.builtin.systemd": {"state": state}}
        for name, state in systemd.items()
    )
    _check([{"block": [stop, start], "always": [guard]}])
    with pytest.raises(AssertionError, match="not selected by the same tags"):
        _check([{"block": [stop], "tags": ["extra"]}, start, guard])


@pytest.mark.parametrize("name", [_STOP, _START])
def test_a_missing_one_is_noticed(name) -> None:
    tasks = _role()
    (task,) = [task for task in walk_tasks(tasks) if task.get("name") == name]
    task["name"] = "renamed"
    with pytest.raises(AssertionError, match="expected one task named"):
        _check(tasks)
