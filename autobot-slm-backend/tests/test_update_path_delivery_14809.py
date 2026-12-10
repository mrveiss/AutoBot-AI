# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The update path must deliver before it consumes, and verify in a way that can fail.

Four defects that shared one property: the playbook parses fine either way, so
only a live run exposed them.

#14809 — the ai-stack role installed from `requirements-ai.txt` and refreshed
         that file *afterwards*, in the application-source loop. A bad
         requirements file was therefore self-perpetuating: the failing install
         aborted the play before the copy that would replace it. The node kept
         installing spacy long after #14279 removed it for lacking py3.14
         wheels, and the fix could not arrive.

#14701 — Play 3's "Check SLM health" carried `ignore_errors: true` and fed only
         the summary text, so a run whose SLM never came back still reported
         "Fleet Update Complete" and exited zero.

#14700 — the slm-admin-ui systemd tasks relied on the caller escalating, the
         same shape that broke in #14693.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_AI_STACK = _ANSIBLE / "roles" / "ai-stack" / "tasks" / "main.yml"
_SLM_MANAGER = _ANSIBLE / "roles" / "slm_manager" / "tasks" / "main.yml"
_PLAYBOOK = _ANSIBLE / "playbooks" / "update-all-nodes.yml"


def _load(path: Path):
    assert path.is_file(), f"file under test is missing: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _index_of(tasks, needle: str) -> int:
    for i, t in enumerate(tasks):
        if isinstance(t, dict) and needle in str(t.get("name", "")):
            return i
    raise AssertionError(f"no task matching {needle!r} — this guard would pass vacuously")


def test_ai_stack_delivers_requirements_before_installing_from_them() -> None:
    """The regression: delivery must not be gated behind the step it unbreaks."""
    tasks = _load(_AI_STACK)
    deliver = _index_of(tasks, "Deploy requirements-ai.txt")
    filtered = _index_of(tasks, "Create filtered AI-stack requirements")
    install = _index_of(tasks, "Install AI Python packages from requirements")
    assert deliver < filtered < install, (
        "requirements-ai.txt is delivered after it is filtered/installed — a bad "
        f"requirements file becomes unfixable (deliver={deliver}, filter={filtered}, install={install})"
    )


def test_requirements_are_not_delivered_twice() -> None:
    """Copying it again later would reintroduce the ordering ambiguity."""
    raw = _AI_STACK.read_text(encoding="utf-8")
    assert (
        raw.count("ai-stack/requirements-ai.txt") == 1
    ), "requirements-ai.txt is referenced more than once — the later copy is the one that used to be too late"


def test_play_three_health_check_can_fail_the_run() -> None:
    """A stage named Verify that cannot fail is worse than no stage."""
    plays = _load(_PLAYBOOK)
    for play in plays:
        for task in play.get("tasks") or []:
            if "Check SLM health" in str(task.get("name", "")):
                assert (
                    task.get("ignore_errors") is not True
                ), "Play 3's health check still ignores errors — a run can report complete with the SLM down"
                assert task.get("until"), "the health check does not retry, so it races the restart before it"
                return
    raise AssertionError("no 'Check SLM health' task found — this guard would pass vacuously")


_INCLUDE_KEYS = (
    "ansible.builtin.include_tasks",
    "include_tasks",
    "ansible.builtin.import_tasks",
    "import_tasks",
)
_BLOCK_KEYS = ("block", "rescue", "always")


def _included_file(task: dict):
    """The task file a task includes (string or `{file: ...}` form), else None."""
    for key in _INCLUDE_KEYS:
        value = task.get(key)
        if value:
            return value if isinstance(value, str) else value.get("file")
    return None


def _role_tasks(path: Path, root: Path, seen: set | None = None) -> list[dict]:
    """Every task in `path`, following includes that resolve inside `root`.

    The slm-admin-ui tasks moved from main.yml into an included file (#20505), so a guard that
    reads main.yml alone sees none of them. Includes pointing outside `root` (shared tasks) are
    not this role's tasks and are skipped; block/rescue/always are descended into.
    """
    seen = set() if seen is None else seen
    path = path.resolve()
    if path in seen:
        return []
    seen.add(path)
    out: list[dict] = []
    stack = list(reversed(_load(path) or []))
    while stack:
        task = stack.pop()
        if not isinstance(task, dict):
            continue
        out.append(task)
        for key in _BLOCK_KEYS:
            stack.extend(reversed(task.get(key) or []))
        target = _included_file(task)
        if isinstance(target, str) and "{{" not in target:
            child = (path.parent / target).resolve()
            if child.is_file() and root.resolve() in child.parents:
                out.extend(_role_tasks(child, root, seen))
    return out


def test_admin_ui_systemd_tasks_escalate() -> None:
    """Same shape as #14693: root-owned writes must not depend on the caller."""
    tasks = _role_tasks(_SLM_MANAGER, _SLM_MANAGER.parent)
    admin = [t for t in tasks if "slm-admin-ui" in str(t.get("name", ""))]
    assert admin, "no slm-admin-ui tasks found — this guard would pass vacuously"
    missing = [t.get("name") for t in admin if t.get("become") is not True]
    assert not missing, f"these tasks write systemd state without escalating: {missing}"


def test_admin_ui_guard_follows_includes_and_stays_non_vacuous(tmp_path: Path) -> None:
    """The include walker finds nested tasks and does not leave the role's task dir."""
    (tmp_path / "inner.yml").write_text('- name: "slm-admin-ui x"\n  become: true\n', encoding="utf-8")
    (tmp_path / "main.yml").write_text(
        "- block:\n    - ansible.builtin.include_tasks: inner.yml\n"
        "- ansible.builtin.include_tasks: ../outside.yml\n",
        encoding="utf-8",
    )
    (tmp_path.parent / "outside.yml").write_text('- name: "slm-admin-ui y"\n', encoding="utf-8")
    names = [t.get("name") for t in _role_tasks(tmp_path / "main.yml", tmp_path)]
    assert "slm-admin-ui x" in names and "slm-admin-ui y" not in names
