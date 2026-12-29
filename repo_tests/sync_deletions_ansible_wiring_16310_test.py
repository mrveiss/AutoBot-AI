# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16310 owner decision: every role that syncs code runs the deletion tasks
right after its own sync task, and writes this module's marker only after
deletion succeeds -- inside a block/rescue so one node's planning failure
never aborts the fleet (#16310 review, BLOCKING 2), and only after resolving
each candidate's real path on the target so a symlinked parent cannot escape
the deployed dir (#16310 review, HIGH). Asserted on task ORDER and structure,
not text -- a deletion task present anywhere in the file would pass a
substring check while still running before the sync it is supposed to
follow, inside no failure boundary, or with no containment check at all.

Covers roles/backend, roles/frontend, roles/slm_manager (SLM backend),
roles/slm_agent (its own main.yml, imported in full by update-all-nodes.yml
on both plays -- #16310 review round 6), and playbooks/update-all-nodes.yml
directly for every component PLAY 1/PLAY 2 actually sync (self-update:
slm-backend/slm-frontend/autobot_shared; fleet update: backend, backend's
autobot_shared, frontend, npu-worker, browser-worker, ai-stack, the
non-backend-node autobot_shared -- unarchive-based, not
`ansible.posix.synchronize`, per #16310 review).

#16310 review round 6, BLOCKING (reachability): update-all-nodes.yml is the
ONLY updater a GUI user can reach, and it applies roles/backend and
roles/frontend via targeted `include_role ... tasks_from` includes only
(the #12959 delivery contract) or raw `unarchive:` tasks written directly in
this playbook -- it never runs either role's main.yml. A deletion task or
AC4's npu_workers cleanup that existed ONLY in main.yml was ordered
correctly on paper and reachable from nothing a GUI Update All click
actually runs. So `roles/*/tasks/main.yml` entries below are asserted
ONLY as the provisioning-path wiring (site.yml, provision-fleet-roles.yml
Phase 4a/4b run each role's main.yml in full) -- every component
update-all-nodes.yml itself updates is asserted directly against that
playbook's own tasks, never against main.yml as a proxy for it.

Lives in repo_tests/ because CI's shard command passes an explicit path list
and autobot-slm-backend/ansible is not on it (mirrors
repo_tests/ansible_backend_path_defects_15560_test.py).
"""

from __future__ import annotations

import ast
import re

import pytest
import yaml
from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

_REPO_ROOT = repo_root()
_ANSIBLE_ROOT = _REPO_ROOT / "autobot-slm-backend" / "ansible"
_SHARED_TASK_FILE = _ANSIBLE_ROOT / "roles" / "_shared" / "tasks" / "sync_deletions.yml"
_UPDATE_ALL_PLAYBOOK = "playbooks/update-all-nodes.yml"
_SYNC_DELETIONS_INCLUDE = "sync_deletions.yml"
_MARKER = ".autobot_sync_deletions_commit"

# (file relative to _ANSIBLE_ROOT, name-substring of the sync task the
# deletion task must follow). Provisioning-only entries (main.yml, never run
# by update-all-nodes.yml) are labeled; every update-all-nodes.yml entry
# below is a component that playbook itself syncs.
_SYNC_THEN_DELETE_SITES: tuple[tuple[str, str], ...] = (
    # Provisioning path only (site.yml / provision-fleet-roles.yml Phase 4a/4b
    # run the role's main.yml in full) -- the reachability half of this claim is
    # test_provisioning_playbooks_run_the_role_in_full in sync_deletions_delivery_paths_test.py.
    ("roles/backend/tasks/main.yml", "Sync autobot-backend code from code_source"),
    ("roles/frontend/tasks/main.yml", "Sync frontend code from code_source"),
    ("roles/slm_manager/tasks/main.yml", "Sync SLM backend code from code_source"),
    # roles/slm_agent/tasks/main.yml is import_role'd in FULL by BOTH
    # update-all-nodes.yml plays (see test_slm_agent_role_is_imported_in_full_by_update_all_nodes
    # in sync_deletions_delivery_paths_test.py) -- unlike backend/frontend, this one IS reachable from the
    # update path through its own main.yml.
    ("roles/slm_agent/tasks/main.yml", "SLM Agent | Copy agent source modules from code_source (#18548)"),
    # update-all-nodes.yml PLAY 1 (SLM self-update).
    (_UPDATE_ALL_PLAYBOOK, "SLM | Deploy autobot-slm-frontend"),
    # update-all-nodes.yml PLAY 2 (fleet update) -- every component it syncs.
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] Backend | Deploy autobot-backend"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] Backend | Deploy autobot_shared"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] Frontend | Deploy autobot-frontend"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] NPU | Deploy autobot-npu-worker"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] Browser | Deploy autobot-browser-worker"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] AI Stack | Deploy ai_api_server and requirements"),
    (_UPDATE_ALL_PLAYBOOK, "[PLAY 2] Shared | Deploy autobot_shared"),
)


def _load_tasks(rel_path: str) -> list[dict]:
    path = _ANSIBLE_ROOT / rel_path
    assert path.is_file(), f"{path} not found -- #16310 wiring test target moved or was deleted"
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, list) else loaded.get("tasks", [])


def _flatten(entries: list[dict]) -> list[dict]:
    """A playbook is a list of PLAYS (hosts + tasks); a role's tasks/main.yml
    is a flat task list that may still wrap a run of tasks in `block:` (e.g.
    roles/backend/tasks/main.yml's restart-guard block, which is where the
    sync task actually lives). Recurse into play.tasks for anything that
    looks like a play (a "hosts" key) -- a play commonly ALSO has "name", so
    that alone cannot tell a play from a task -- and into `block:` bodies."""
    flat: list[dict] = []
    for entry in entries:
        if "hosts" in entry and "tasks" in entry:
            flat.extend(_flatten(entry["tasks"]))
        elif "block" in entry:
            flat.append(entry)
            flat.extend(_flatten(entry["block"]))
        else:
            flat.append(entry)
    return flat


def _index_of(tasks: list[dict], predicate) -> int:
    for i, task in enumerate(tasks):
        if predicate(task):
            return i
    return -1


def _includes_sync_deletions(task: dict) -> bool:
    target = task.get("ansible.builtin.include_tasks") or task.get("include_tasks")
    return bool(target) and _SYNC_DELETIONS_INCLUDE in str(target)


def _shared_task() -> dict:
    """The single top-level `name` + `block` + `rescue` task in the shared file."""
    tasks = _load_tasks("roles/_shared/tasks/sync_deletions.yml")
    assert len(tasks) == 1, f"expected exactly one top-level task (block/rescue), found {len(tasks)}"
    task = tasks[0]
    assert "block" in task and "rescue" in task, "sync_deletions.yml's one task must be a block/rescue (#16310)"
    return task


def _writes_marker(task: dict) -> bool:
    return _MARKER in str(task.get("ansible.builtin.copy", {}).get("dest", ""))


@pytest.mark.parametrize("rel_path,sync_task_name", _SYNC_THEN_DELETE_SITES)
def test_deletion_task_runs_immediately_after_its_sync_task(rel_path: str, sync_task_name: str) -> None:
    tasks = _flatten(_load_tasks(rel_path))
    sync_index = _index_of(tasks, lambda t: sync_task_name in str(t.get("name", "")))
    assert sync_index != -1, f"{rel_path}: sync task {sync_task_name!r} not found"

    delete_index = _index_of(tasks[sync_index:], _includes_sync_deletions)
    assert delete_index != -1, f"{rel_path}: no sync_deletions.yml include after {sync_task_name!r}"
    # index 0 within the slice would mean the include IS the sync task itself
    assert delete_index > 0, f"{rel_path}: sync_deletions.yml include must be a task AFTER the sync, not the sync"


# --------------------------------------------------------------------------
# BLOCKING 1: bootstrap enumeration cost
# --------------------------------------------------------------------------


def _read_literal_string_collection(source: str, var_name: str) -> set[str]:
    """The string members of *var_name*'s literal collection in *source*,
    read with ``ast`` rather than imported.

    repo_tests cannot import autobot-slm-backend packages -- it is a
    separate source root -- and a by-path load would pull in
    deploy_artifacts.py's own imports too, which is exactly what
    repo_tests/by_path_loaded_modules_are_package_free_test.py polices
    against (#16310 review round 7). Handles both shapes this module uses:
    ``NAME: frozenset[str] = frozenset({...})`` and
    ``NAME: tuple[str, ...] = (...)``. Asserts the shape is still a literal
    rather than silently returning an empty set if it ever stops being one
    -- callers are told to switch to the by-path route deliberately instead.
    """
    tree = parse_cache.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_names = [node.target.id]
        elif isinstance(node, ast.Assign):
            target_names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        else:
            continue
        if var_name not in target_names:
            continue

        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset":
            assert value.args, f"{var_name}: frozenset() call has no literal argument"
            value = value.args[0]
        assert isinstance(value, (ast.Set, ast.Tuple, ast.List)), (
            f"{var_name}: expected a literal set/tuple/list (or frozenset(...) of one), found "
            f"{type(value).__name__} instead -- the by-path import route needs picking deliberately"
        )
        values = {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        assert len(values) == len(value.elts), f"{var_name}: literal contains a non-string-constant element"
        return values
    raise AssertionError(f"{var_name}: no assignment found in {len(source.splitlines())}-line source")


def test_bootstrap_find_prunes_the_same_artifact_vocabulary_as_deploy_artifacts() -> None:
    """The `find ... -prune` name list must match ARTIFACT_DIRS/
    ARTIFACT_DIR_SUFFIXES exactly -- a hand-mirrored copy that drifts is the
    #14231 failure mode arriving in a new place."""
    deploy_artifacts_source = (_REPO_ROOT / "autobot-slm-backend" / "services" / "deploy_artifacts.py").read_text(
        encoding="utf-8"
    )
    artifact_dirs = _read_literal_string_collection(deploy_artifacts_source, "ARTIFACT_DIRS")
    artifact_dir_suffixes = _read_literal_string_collection(deploy_artifacts_source, "ARTIFACT_DIR_SUFFIXES")

    text = _SHARED_TASK_FILE.read_text(encoding="utf-8")
    # Anchored on the real invocation (`find {{ sync_deletions_target_dir }}
    # ...`), not a bare `r"find .*?-prune"` -- this file's own header prose
    # mentions both "find" and "-prune" in comments well before the actual
    # command (documenting the newline-in-filename residual limitation), and
    # a non-greedy DOTALL scan from the first "find" landed on THAT comment
    # text instead of the command, silently matching zero `-name` tokens.
    # repo_tests/sync_deletions_ansible_wiring_16310_test.py review round 7.
    find_block = re.search(r"find\s+\{\{\s*sync_deletions_target_dir\s*\}\}.*?-prune", text, re.DOTALL)
    assert find_block, "no `find {{ sync_deletions_target_dir }} ... -prune` command found in sync_deletions.yml"

    names = set(re.findall(r"-name\s+'?\*?([\w.\-]+)'?", find_block.group(0)))
    # ARTIFACT_DIR_SUFFIXES entries (".egg-info") are matched via `*.egg-info`;
    # stripping only the leading `*` (not the dot) leaves ".egg-info", matching
    # the literal suffix value -- no dot-stripping on either side.
    expected = artifact_dirs | artifact_dir_suffixes
    missing = expected - names
    assert missing == set(), f"find -prune is missing artifact names: {missing}"


def test_no_ansible_find_module_walks_the_full_target_tree() -> None:
    """ansible.builtin.find's `excludes:` only trims the RESULT list, not the
    walk -- it must not be used for the present-files enumeration, or a
    venv/node_modules tree gets walked file-by-file regardless."""
    task = _shared_task()
    for sub in task["block"]:
        assert "ansible.builtin.find" not in sub, (
            f"{sub.get('name')}: ansible.builtin.find walks the whole tree even with excludes -- "
            "use `find ... -prune` (ansible.builtin.command) instead"
        )


# --------------------------------------------------------------------------
# BLOCKING 2: blast radius -- block/rescue, marker never written on failure
# --------------------------------------------------------------------------


def test_deletion_tasks_are_wrapped_in_a_block_with_a_rescue() -> None:
    task = _shared_task()
    assert task["block"], "block is empty"
    assert task["rescue"], "rescue is empty"


def test_rescue_never_writes_the_marker() -> None:
    task = _shared_task()
    for sub in task["rescue"]:
        assert not _writes_marker(sub), "rescue must never write the marker -- the next run must retry"


def test_rescue_reports_the_component_target_and_error() -> None:
    task = _shared_task()
    messages = " ".join(str(sub.get("ansible.builtin.debug", {}).get("msg", "")) for sub in task["rescue"])
    assert "sync_deletions_label" in messages or "{{ sync_deletions_label" in messages
    assert "sync_deletions_target_dir" in messages or "{{ sync_deletions_target_dir" in messages
    assert "ansible_failed_result" in messages, "rescue must surface the actual error, not just a static message"


def test_marker_write_is_the_last_task_in_the_block() -> None:
    """The marker write must be the LAST task in the block -- it must never
    run before, or concurrently with, the deletion step it is supposed to
    follow (#16310 review, BLOCKING 1's ordering rule)."""
    task = _shared_task()
    block = task["block"]
    marker_index = _index_of(block, _writes_marker)
    assert marker_index != -1, "no marker-write task found in the block"
    assert marker_index == len(block) - 1, "the marker write must be the LAST task in the block"


def test_shared_task_file_never_touches_deployed_commit() -> None:
    """#16310 review, BLOCKING 1: this module must never WRITE .deployed_commit
    -- only a read-only slurp bootstrap of it is allowed."""
    task = _shared_task()
    for sub in task["block"] + task["rescue"]:
        copy_args = sub.get("ansible.builtin.copy")
        if copy_args:
            assert ".deployed_commit" not in str(
                copy_args.get("dest", "")
            ), f"{sub.get('name')}: writes .deployed_commit -- the SLM self-update's C4 skip-gate marker"


# --------------------------------------------------------------------------
# HIGH: symlinked parent on the target
# --------------------------------------------------------------------------


def _delete_step() -> dict:
    task = _shared_task()
    delete_step = next((sub for sub in task["block"] if "remove" in str(sub.get("name", "")).lower()), None)
    assert delete_step is not None, "no deletion step found in the block"
    return delete_step


def test_the_delete_step_resolves_containment_before_removing_anything() -> None:
    """The deletion step must consume only the contained list -- resolved on
    the TARGET (the controller cannot see a remote target's real filesystem),
    never trusting the (lexically-checked-only) planner output alone."""
    delete_step = _delete_step()
    body = str(delete_step.get("ansible.builtin.shell", {}).get("cmd", ""))
    assert "realpath" in body, "the deletion step must resolve real paths before removing anything"
    assert "root_real" in body and "cand_real" in body, "the deletion step must compare candidate to root real paths"
    # No blind `ansible.builtin.file: state=absent` loop over the raw plan.
    assert "ansible.builtin.file" not in delete_step or delete_step.get("ansible.builtin.file", {}).get("state") != (
        "absent"
    )


def _delete_step_raw_cmd() -> str:
    return str(_delete_step()["ansible.builtin.shell"]["cmd"])


def _delete_step_interpreter() -> str:
    """YAML-declared interpreter (#16310 round 12, B1); default /bin/sh
    (ansible's own default) so a removed `executable:` fails this canary."""
    return (_delete_step().get("args") or {}).get("executable", "/bin/sh")


def _render_delete_cmd(target_dir, delete_list_path) -> str:
    """Substitute the target dir and delete-list file path (#16310 N4: no heredoc)."""
    rendered = _delete_step_raw_cmd().replace("{{ sync_deletions_target_dir }}", str(target_dir))
    return rendered.replace("{{ _sd_delete_list_file.path }}", str(delete_list_path))


def test_the_delete_step_shell_resists_injection_and_path_escapes(tmp_path) -> None:
    """#16310 round 4 MEDIUM: pull the REAL `cmd:` out of the shared task
    file, render it with a crafted delete list, and run it against a real
    tree with hostile filenames -- proving the quoting holds, not asserted.
    Round 9: the injection payload is slash-free (``touch INJECTED``); the
    script runs with ``cwd=tmp_path``. Round 12: N4 adds
    ``AUTOBOT_SYNC_DELETIONS_LIST`` (the retired heredoc terminator) as an
    ordinary candidate now that the list travels as a real file; B1 part two
    runs under ``_delete_step_interpreter()``, read from the YAML, not a
    hard-coded ``bash -c``.
    """
    import subprocess

    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    injected_marker = tmp_path / "INJECTED"

    ordinary_hostile = [
        "safe with spaces.txt",
        "quote'name.txt",
        "back`tick.txt",
        "dollar$(touch INJECTED).txt",
        "semi;colon.txt",
        "pipe|char.txt",
        "-leading-dash.txt",
        "AUTOBOT_SYNC_DELETIONS_LIST",
    ]
    for name in ordinary_hostile:
        (root / name).write_text("x", encoding="utf-8")

    escape_link = root / "escape_link"
    escape_link.symlink_to(outside)
    escaped_payload = outside / "payload.txt"
    escaped_payload.write_text("do not delete", encoding="utf-8")

    delete_list = [*ordinary_hostile, "../outside_target.txt", "escape_link/payload.txt"]
    delete_list_file = tmp_path / "delete-list"
    delete_list_file.write_text("\n".join(delete_list) + "\n", encoding="utf-8")
    script = _render_delete_cmd(root, delete_list_file)
    interpreter = _delete_step_interpreter()

    result = subprocess.run([interpreter, "-c", script], capture_output=True, text=True, check=False, cwd=str(tmp_path))

    assert not injected_marker.exists(), f"injection executed a command: {result.stderr}"
    assert result.returncode == 1, f"the script must fail when it refused an escaping candidate: {result.stderr}"
    for name in ordinary_hostile:
        assert not (root / name).exists(), f"{name!r} should have been deleted"
    assert escaped_payload.exists(), "a path resolving outside the root must survive"
    assert "REFUSED" in result.stderr


# --------------------------------------------------------------------------
# Standards
# --------------------------------------------------------------------------


def test_shared_task_file_has_no_hardcoded_opt_autobot() -> None:
    """#16310 review Standards: {{ autobot.base_dir }}, never a literal."""
    text = _SHARED_TASK_FILE.read_text(encoding="utf-8")
    assert "/opt/autobot" not in text, "sync_deletions.yml hardcodes /opt/autobot -- use {{ autobot.base_dir }}"


# --------------------------------------------------------------------------
# BLOCKING 3: the marker must never be wiped by a delete-style sync
# --------------------------------------------------------------------------


def _delete_style_syncs() -> list[tuple[str, str, dict]]:
    found = []
    for path in sorted(_ANSIBLE_ROOT.rglob("*.yml")):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:  # pragma: no cover - malformed files fail elsewhere
            continue

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                sync = node.get("ansible.posix.synchronize") or node.get("synchronize")
                if isinstance(sync, dict) and sync.get("delete"):
                    found.append((path.relative_to(_ANSIBLE_ROOT).as_posix(), node.get("name"), sync))
                for value in node.values():
                    walk(value)

        walk(document)
    return found


def test_every_delete_style_sync_excludes_the_deletion_marker() -> None:
    """#16310 review, BLOCKING 3: roles/slm_manager's `delete: true` sync
    deleted the marker before the next run's slurp, every time. Direct
    companion to tests/api/test_host_state_excludes_14231.py's generic
    HOST_STATE_EXCLUDES check -- asserted here by name too since this IS the
    exact bug that check now also catches once SYNC_DELETIONS_MARKER is in
    HOST_STATE_EXCLUDES."""
    syncs = _delete_style_syncs()
    assert len(syncs) >= 6, f"only {len(syncs)} delete-style syncs found -- the scan did not reach the ansible tree"

    gaps = [
        f"{source}: {name}" for source, name, sync in syncs if f"--exclude=/{_MARKER}" not in sync.get("rsync_opts", [])
    ]
    assert gaps == [], f"delete-style sync(s) do not exclude the deletion marker: {gaps}"
