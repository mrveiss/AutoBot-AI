# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A tagged dynamic include hands its tags to the tasks it includes (#20782).

``tags:`` on ``include_tasks``/``include_role`` selects only the include itself. Under ``--tags backend`` the
include runs, and every task inside that does not carry the tag is skipped without a word, so the run ends green
with the work not done. ``apply: {tags: [...]}`` hands the tags on. The tags of an enclosing block or play reach
the included tasks without it, and ``import_*`` is static, so neither needs an ``apply``.

Passing a tag on selects EVERY task of the target. Where the target already gives that tag to only some of its
tasks, that would run far more than the tag names, so those tags are listed in ``_TARGET_SELECTS`` and are not
passed on. The sweep can't tell a wanted wide run from an unwanted one; look at the target before adding ``apply``.

The second half pins what a tagged run of the fleet update reads from tasks that have other tags: the archives and
dependency flags of the first play, the co-located frontend flag, and the DNS and fleet lists.

Limit: a tag built from a Jinja expression is compared as text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml
from repo_tests._ansible_tasks import ansible_yaml_files, eval_when, load_tasks, named, when_of
from repo_tests._paths import repo_root
from repo_tests._reach import declare

_TREE = "autobot-slm-backend/ansible"
_ANSIBLE = repo_root() / _TREE
_UPDATE = _ANSIBLE / "playbooks" / "update-all-nodes.yml"
_DYNAMIC = ("include_tasks", "include_role", "ansible.builtin.include_tasks", "ansible.builtin.include_role")
_NESTED = ("block", "rescue", "always")
_PLAY_LISTS = ("pre_tasks", "tasks", "post_tasks")
#: Over 230 tagged includes when declared; far fewer means the walk stopped seeing them.
_SITE_FLOOR = 150

#: (file, include) -> {tag the target's own tasks carry: why passing it on would run too much}.
_TARGET_SELECTS: dict[tuple[str, str], dict[str, str]] = {
    ("playbooks/apply-firewall.yml", "Apply common role (firewall configuration)"): {
        "firewall": "the rest of the role installs packages, creates users and edits hostname and DNS"
    },
    ("playbooks/reset-firewall.yml", "Apply common role (includes UFW reset + rule application)"): {
        "firewall": "as in apply-firewall.yml",
        "firewall-reset": "as in apply-firewall.yml",
    },
    ("playbooks/enroll-node.yml", "Phase 1.5 - Service Authentication Keys"): {
        "keys": "the rest of the role turns service-auth enforcement on"
    },
    ("playbooks/update-all-nodes.yml", "[PLAY 2b] Database | Deploy role-owned service files (#13535)"): {
        "chromadb": "the rest of the file rewrites the Redis service"
    },
    ("roles/ai-stack/tasks/main.yml", "AI Stack | Deploy service files"): {
        "config": "the rest of the file renders the service units and restarts them"
    },
    ("roles/browser/tasks/main.yml", "Browser | Deploy service units"): {
        "systemd": "the rest of the file renders the env file"
    },
    ("roles/slm_manager/tasks/main.yml", "SLM | Deploy and enable the backend systemd unit (#14624)"): {
        "frontend": "the rest of the file renders the backend units and restarts the backend"
    },
}
_TARGET_FILES = {
    "playbooks/apply-firewall.yml": "roles/common/tasks/main.yml",
    "playbooks/reset-firewall.yml": "roles/common/tasks/main.yml",
    "playbooks/enroll-node.yml": "roles/service_auth/tasks/main.yml",
    "playbooks/update-all-nodes.yml": "roles/redis/tasks/code_only.yml",
    "roles/ai-stack/tasks/main.yml": "roles/ai-stack/tasks/code_only.yml",
    "roles/browser/tasks/main.yml": "roles/browser/tasks/code_only.yml",
    "roles/slm_manager/tasks/main.yml": "roles/slm_manager/tasks/service_units.yml",
}


class _VaultTolerantLoader(yaml.SafeLoader):
    """Reads ``!vault`` and other custom tags as nothing, so an inventory file does not stop the sweep."""


_VaultTolerantLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _yaml_files(root: Path) -> list[Path]:
    """The Ansible YAML files, without the fixtures that hold a defect on purpose."""
    tree = root / _TREE
    return [p for p in ansible_yaml_files(tree) if "fixtures" not in p.relative_to(tree).parts]


REACH = declare(
    "ansible-include-passes-its-tags-20782",
    discover=_yaml_files,
    roots=(_TREE,),
    what="Ansible YAML files whose dynamic includes are checked",
    # 401 when declared; pinned because the base has no such declaration to measure yet
    floor=381,
    growth=40,
)


def _tag_set(value: Any) -> set[str]:
    if isinstance(value, str):
        return {tag.strip() for tag in value.split(",")}
    return {str(tag) for tag in value or []}


def _applied(task: dict, module: str) -> set[str]:
    """The tags in ``apply``, which sits in the module's mapping or, for the string form, under ``args``."""
    found: set[str] = set()
    for options in (task[module], task.get("args")):
        if isinstance(options, dict):
            found |= _tag_set((options.get("apply") or {}).get("tags"))
    return found


def _tagged_includes(tasks: Any, inherited: frozenset[str] = frozenset()) -> Iterator[tuple[str, set[str]]]:
    """(name, tags the included tasks do not get) for every tagged dynamic include, blocks included."""
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        own = _tag_set(task.get("tags"))
        for module in _DYNAMIC:
            if module in task and own:
                yield str(task.get("name")), own - inherited - _applied(task, module)
        for key in _NESTED:
            if isinstance(task.get(key), list):
                yield from _tagged_includes(task[key], inherited | own)


def _sites(text: str) -> list[tuple[str, set[str]]]:
    """Every tagged dynamic include in a playbook or a task file. Handlers ignore tags, so they are left out."""
    found: list[tuple[str, set[str]]] = []
    for document in yaml.load_all(text, Loader=_VaultTolerantLoader):  # noqa: S506 - a SafeLoader subclass
        for entry in document if isinstance(document, list) else []:
            if isinstance(entry, dict) and "hosts" in entry:
                play_tags = frozenset(_tag_set(entry.get("tags")))
                for key in _PLAY_LISTS:
                    found += _tagged_includes(entry.get(key), play_tags)
            else:
                found += _tagged_includes([entry])
    return found


def test_every_tagged_include_passes_its_tags_on() -> None:
    seen, missing, kept = 0, [], set()
    for path in REACH.examined(repo_root()):
        if "handlers" in path.parts:
            continue
        for name, lost in _sites(path.read_text(encoding="utf-8")):
            seen += 1
            site = (path.relative_to(_ANSIBLE).as_posix(), name)
            kept |= {(*site, tag) for tag in lost & _TARGET_SELECTS.get(site, {}).keys()}
            if lost - _TARGET_SELECTS.get(site, {}).keys():
                missing.append(f"{site[0]}: {name}: {sorted(lost - _TARGET_SELECTS.get(site, {}).keys())}")
    assert seen >= _SITE_FLOOR, f"only {seen} tagged includes seen: the walk went blind"
    assert not missing, (
        "these includes run under --tags but their tasks do not; add `apply: {tags: [...]}` with the same tags "
        "(under `args:` when the include is a plain string):\n  " + "\n  ".join(missing)
    )
    listed = {(*site, tag) for site, tags in _TARGET_SELECTS.items() for tag in tags}
    assert kept == listed, f"passed on or gone, so running too much or listed for nothing: {sorted(listed - kept)}"


def _task_tags(tasks: Any) -> Iterator[set[str]]:
    for task in tasks or []:
        yield _tag_set(task.get("tags"))
        for key in _NESTED:
            yield from _task_tags(task.get(key))


@pytest.mark.parametrize(("site", "tags"), list(_TARGET_SELECTS.items()), ids=lambda value: str(value)[:60])
def test_a_tag_left_to_the_target_is_carried_by_only_some_of_its_tasks(site: tuple, tags: dict) -> None:
    """None would mean the run skips everything again; all would mean the exception is not needed."""
    target = list(_task_tags(load_tasks(_ANSIBLE / _TARGET_FILES[site[0]])))
    for tag in tags:
        carrying = sum(tag in own for own in target)
        assert 0 < carrying < len(target), f"{tag}: {carrying} of {len(target)} tasks"


def test_a_firewall_reset_puts_the_rules_back() -> None:
    """The reset removes every allow rule, SSH among them; a run limited to its tag stopped there."""
    tasks = load_tasks(_ANSIBLE / "roles" / "common" / "tasks" / "main.yml")
    firewall = [t for t in tasks if "firewall" in t.get("tags", [])]
    assert any("Enable firewall" in t["name"] for t in firewall)
    assert [t["name"] for t in firewall if "firewall-reset" not in t["tags"]] == []


@pytest.mark.parametrize(
    "text",
    [
        "- name: x\n  include_tasks: a.yml\n  tags: [one]\n",
        "- name: x\n  ansible.builtin.include_tasks: a.yml\n  tags: one\n",
        "- name: x\n  ansible.builtin.include_role:\n    name: r\n    apply:\n      become: true\n  tags: [one]\n",
        "- name: x\n  include_role:\n    name: r\n    apply:\n      tags: [two]\n  tags: [one, two]\n",
        "- hosts: all\n  tasks:\n    - name: x\n      include_role: {name: r}\n      tags: [one]\n",
        "- block:\n    - name: x\n      include_tasks: a.yml\n      tags: [one]\n  tags: [other]\n",
    ],
    ids=["string", "string-tag", "become-only", "one-of-two", "in-a-play", "in-a-block"],
)
def test_an_include_that_keeps_a_tag_to_itself_is_found(text: str) -> None:
    assert _sites(text) == [("x", {"one"})]


@pytest.mark.parametrize(
    "text",
    [
        "- name: x\n  include_tasks: a.yml\n  args:\n    apply:\n      tags: [one]\n  tags: [one]\n",
        "- name: x\n  include_tasks:\n    file: a.yml\n    apply: {tags: one}\n  tags: [one]\n",
        "- name: x\n  include_role:\n    name: r\n    apply:\n      tags: [one, two]\n  tags: [one]\n",
        "- block:\n    - name: x\n      include_tasks: a.yml\n      tags: [one]\n  tags: [one]\n",
        "- hosts: all\n  tags: [one]\n  tasks:\n    - name: x\n      include_tasks: a.yml\n      tags: [one]\n",
    ],
    ids=["args", "file-form", "role", "tag-from-the-block", "tag-from-the-play"],
)
def test_an_include_that_passes_its_tags_on_is_accepted(text: str) -> None:
    assert _sites(text) == [("x", set())]


@pytest.mark.parametrize(
    "text",
    ["- name: x\n  include_tasks: a.yml\n", "- name: x\n  import_tasks: a.yml\n  tags: [one]\n"],
    ids=["untagged", "static-import"],
)
def test_what_needs_no_apply_is_not_a_site(text: str) -> None:
    assert _sites(text) == []


# --- what a tagged run of the fleet update depends on -----------------------------------------


def _play(fragment: str) -> dict:
    return named(yaml.safe_load(_UPDATE.read_text(encoding="utf-8")), fragment)


def test_the_archives_are_built_and_removed_on_every_run() -> None:
    """Untagged, `--tags backend` unpacked whatever archive an earlier run had left behind."""
    build = _play("Play 0")
    assert "always" in build["tags"]
    assert named(build["tasks"], "Create component archives") and named(build["tasks"], "Set dependency change flags")
    assert "always" in named(_play("Play 3")["tasks"], "Clean up deploy archives")["tags"]


def test_a_branch_that_is_not_allowed_is_refused_before_the_checkout_changes() -> None:
    """This play runs on every tagged run, and its sync force-switches the SLM's checkout."""
    names = [task["name"] for task in _play("Play 0")["tasks"]]
    refused, synced = (next(i for i, name in enumerate(names) if part in name) for part in ("ABORT - Not", "Sync code"))
    assert refused < synced


@pytest.mark.parametrize("task", ["Create component archives", "Create AI Stack archive"])
def test_an_archive_that_could_not_be_made_fails_the_run(task: str) -> None:
    """In `git archive | gzip` only gzip's result counts without pipefail, and gzip packs an empty input too."""
    build = named(_play("Play 0")["tasks"], task)
    assert build["shell"].startswith("set -o pipefail;")
    assert build["args"]["executable"] == "/bin/bash", "sh may not know pipefail"


@pytest.mark.parametrize(
    ("play", "task", "session"),
    [
        ("Play 1", "Mark node as synced in DB", {"slm_login_play1": {"status": 200}}),
        ("Play 2 -", "Mark node as synced in SLM DB", {"slm_token": "t"}),
    ],
)
def test_a_partial_run_does_not_report_the_node_as_synced(play: str, task: str, session: dict) -> None:
    condition = when_of(named(_play(play)["tasks"], task))
    assert eval_when(condition, ansible_run_tags=["all"], **session)
    assert not eval_when(condition, ansible_run_tags=["backend"], **session)


def test_the_frontend_site_finds_the_co_located_slm_itself() -> None:
    """The updater enters this file on its own, and `--tags frontend` skips the play that also sets the flag."""
    names = [t["name"] for t in load_tasks(_ANSIBLE / "roles" / "frontend" / "tasks" / "code_only.yml")]
    sets = next(i for i, name in enumerate(names) if "Set co-location flag" in name)
    assert sets < next(i for i, name in enumerate(names) if "Configure nginx" in name)


@pytest.mark.parametrize(
    ("role", "task"),
    [("dns", "Generate fleet DNS mappings"), ("distributed_setup", "Gather fleet node information")],
)
def test_the_lists_the_other_tasks_read_are_always_built(role: str, task: str) -> None:
    producer = named(load_tasks(_ANSIBLE / "roles" / role / "tasks" / "main.yml"), task)
    assert "always" in producer["tags"] and "always" in producer["args"]["apply"]["tags"]
