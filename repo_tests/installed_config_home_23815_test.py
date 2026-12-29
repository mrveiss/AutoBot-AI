# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One home for the installed config.yaml: Ansible, ConfigManager, the update and Docker agree (#23815)."""

import ast
import importlib.util
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath

import pytest
import yaml
from repo_tests._ansible_tasks import named
from repo_tests._paths import repo_root

from autobot_shared.paths import resolve_project_root
from tools.lint._parse_cache import parse

ROOT = repo_root()
ANSIBLE = ROOT / "autobot-slm-backend" / "ansible"
ROLE = ANSIBLE / "roles" / "backend"
TRACKED = "autobot-backend/config/config.yaml"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _tasks(node):
    for task in node or []:
        yield task
        for key in ("block", "rescue", "always", "tasks"):
            yield from _tasks(task.get(key))


def _manager_path() -> tuple[str, str]:
    """(config_dir default, file name) as ConfigManager.__init__ states them."""
    tree = parse(_text(ROOT / "autobot-backend" / "config" / "manager.py"))
    init = next(
        f
        for c in tree.body
        if isinstance(c, ast.ClassDef) and c.name == "ConfigManager"
        for f in c.body
        if isinstance(f, ast.FunctionDef) and f.name == "__init__"
    )
    names = [a.arg for a in init.args.args]
    default = init.args.defaults[names.index("config_dir") - (len(names) - len(init.args.defaults))]
    assigned = next(
        s.value for s in init.body if isinstance(s, ast.Assign) and ast.unparse(s.targets[0]) == "self.base_config_file"
    )
    return ast.literal_eval(default), ast.literal_eval(assigned.right)


def test_ansible_writes_the_file_the_manager_reads(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOBOT_PROJECT_ROOT", raising=False)
    for part in ("autobot_shared", "autobot-backend"):
        (tmp_path / part).mkdir()
    (tmp_path / "autobot-backend" / ".env").write_text("", encoding="utf-8")
    root = resolve_project_root(tmp_path / "autobot_shared" / "paths.py")
    defaults = yaml.safe_load(_text(ROLE / "defaults" / "main.yml"))
    assert defaults["backend_config_home"] == "{{ autobot.base_dir }}/config"
    assert defaults["backend_install_dir"] == "{{ autobot.base_dir }}/autobot-backend"
    code_dir = PurePosixPath(tmp_path.as_posix()) / "autobot-backend"
    home = code_dir.parent / "config"
    config_dir, name = _manager_path()
    assert PurePosixPath(root.as_posix()) / config_dir == home

    writes = [
        (t["ansible.builtin.template"]["dest"], t["ansible.builtin.template"].get("force"))
        for t in _tasks(yaml.safe_load(_text(ROLE / "tasks" / "main.yml")))
        if t.get("ansible.builtin.template", {}).get("src") == "config.yaml.j2"
    ]
    assert writes == [("{{ backend_config_home }}/" + name, False)]  # never over an existing file


def test_no_deploy_overwrites_the_copy_in_the_code_folder():
    opts = {
        t["ansible.posix.synchronize"]["src"]: t["ansible.posix.synchronize"].get("rsync_opts", [])
        for t in _tasks(yaml.safe_load(_text(ROLE / "tasks" / "main.yml")))
        if "ansible.posix.synchronize" in t
    }
    assert "--exclude=/config/config.yaml" in opts["{{ code_source_dir }}/autobot-backend/"]
    assert "--exclude=/config.yaml" in opts["{{ code_source_dir }}/autobot-backend/config/"]
    # The update ships a `git archive`, which leaves an export-ignore path out.
    assert f"{TRACKED} export-ignore" in _text(ROOT / ".gitattributes").splitlines()


def test_the_docker_worker_list_is_on_the_config_volume():
    dockerfile = _text(ROOT / "docker" / "backend" / "Dockerfile")
    assert "ln -s /app/config/npu_workers.yaml /app/autobot-backend/config/npu_workers.yaml" in dockerfile
    services = yaml.safe_load(_text(ROOT / "docker-compose.yml"))["services"]
    for name in ("autobot-backend", "autobot-worker", "autobot-celery-beat"):
        assert "backend_config:/app/config" in services[name]["volumes"]


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _adopt_module():
    return _module("adopt_config_yaml_23815", ROLE / "files" / "adopt_config_yaml.py")


def test_an_operators_values_move_once_and_the_file_in_effect_wins(tmp_path):
    module = _adopt_module()
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    shipped = "a: {kept: 1, edited: 1, clash: 1}\n"
    old.write_text("a: {kept: 1, edited: hidden-value, clash: other-value}\nmine: 3\n", encoding="utf-8")
    home.write_text("a: {clash: live}\nonly_home: 4\n", encoding="utf-8")

    said = module.adopt(old, home, shipped)

    merged = {"a": {"clash": "live", "edited": "hidden-value"}, "only_home": 4, "mine": 3}
    assert yaml.safe_load(_text(home)) == merged
    assert said == "moved: a.edited, mine; kept as they are, the old file differs: a.clash"
    assert old.exists()
    home.write_text("only_home: 4\n", encoding="utf-8")
    assert module.adopt(old, home, shipped) == "nothing to move"
    assert yaml.safe_load(_text(home)) == {"only_home": 4}


def test_an_untouched_shipped_copy_adds_nothing(tmp_path):
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text("a: {b: 1}\n", encoding="utf-8")

    _adopt_module().adopt(old, home, "a: {b: 1}\n")

    assert not home.exists()


def test_the_live_file_is_backed_up_and_an_earlier_backup_stays(tmp_path):
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text("mine: 3\n", encoding="utf-8")
    home.write_text("# as it was\nonly_home: 4\n", encoding="utf-8")
    home.chmod(0o640)
    earlier = tmp_path / "config.yaml.before-adopt.0"
    earlier.write_text("earlier\n", encoding="utf-8")

    _adopt_module().adopt(old, home, "a: 1\n")

    backup = tmp_path / "config.yaml.before-adopt.1"
    assert _text(earlier) == "earlier\n"
    assert _text(backup) == "# as it was\nonly_home: 4\n"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert (backup.stat().st_uid, backup.stat().st_gid) == (home.stat().st_uid, home.stat().st_gid)


@pytest.mark.parametrize(
    ("old_text", "shipped"),
    [
        ("key: [hidden-value\n", "a: 1\n"),
        ("- hidden-value\n", "a: 1\n"),
        ("mine: hidden-value\n", ""),
        ("[]\n", "a: 1\n"),
        ("false\n", "a: 1\n"),
    ],
)
def test_a_move_that_cannot_be_made_says_so_without_content(tmp_path, monkeypatch, capsys, old_text, shipped):
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text(old_text, encoding="utf-8")
    monkeypatch.setenv("SHIPPED_CONFIG_YAML", shipped)

    _adopt_module().main(str(old), str(home))

    said = capsys.readouterr().out
    assert said.startswith("NOT moved: ") and "hidden-value" not in said
    assert not home.exists() and not (tmp_path / "config.yaml.adopted").exists()


@pytest.mark.parametrize(
    ("old_mode", "home_mode", "expected"),
    [(0o600, None, 0o600), (0o640, None, 0o640), (0o600, 0o644, 0o600), (0o644, 0o640, 0o640)],
)
def test_moved_values_stay_as_private_as_they_were(tmp_path, old_mode, home_mode, expected):
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text("mine: 3\n", encoding="utf-8")
    old.chmod(old_mode)
    if home_mode is not None:
        home.write_text("only_home: 4\n", encoding="utf-8")
        home.chmod(home_mode)

    _adopt_module().adopt(old, home, "a: 1\n")

    assert yaml.safe_load(_text(home))["mine"] == 3
    assert stat.S_IMODE(home.stat().st_mode) == expected


def test_a_failed_write_leaves_no_live_file_behind(tmp_path, monkeypatch):
    module = _adopt_module()
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text("mine: 3\n", encoding="utf-8")

    def full_disk(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(module, "write_atomically", full_disk)
    with pytest.raises(OSError, match="disk full"):
        module.adopt(old, home, "a: 1\n")

    assert not home.exists()


def test_a_marker_that_cannot_be_written_does_not_hide_the_move(tmp_path, monkeypatch):
    module = _adopt_module()
    old, home = tmp_path / "old.yaml", tmp_path / "config.yaml"
    old.write_text("mine: 3\n", encoding="utf-8")
    write = module.write_atomically

    def no_marker(path, content, **options):
        if path.name == module.MARKER_NAME:
            raise PermissionError("marker")
        write(path, content, **options)

    monkeypatch.setattr(module, "write_atomically", no_marker)

    said = module.adopt(old, home, "a: 1\n")

    assert said.startswith("moved: mine;") and "PermissionError" in said  # "moved:" is what restarts the backend
    assert yaml.safe_load(_text(home)) == {"mine": 3}


def test_a_move_restarts_the_backend_and_workers_and_is_reported():
    tasks = yaml.safe_load(_text(ROLE / "tasks" / "config_adopt.yml"))
    move = named(tasks, "Move an operator's values")
    assert "'restart backend'" in move["notify"] and "item.handler" in move["notify"]
    units = named(tasks, "Check which worker units")["loop"]
    handlers = {h["name"] for h in yaml.safe_load(_text(ROLE / "handlers" / "main.yml"))}
    assert {"restart backend", *(u["handler"] for u in units)} <= handlers
    changed = re.compile(move["changed_when"].split("match('")[1].split("')")[0])
    assert changed.match("moved: a.b; kept")
    assert not changed.match("moved: none; kept") and not changed.match("NOT moved: x")

    written = named(list(_tasks(yaml.safe_load(_text(ROLE / "tasks" / "main.yml")))), "Write config.yaml when")
    assert "NOT moved" in written["when"]


def test_the_update_runs_the_move_and_prints_its_result():
    plays = yaml.safe_load(_text(ANSIBLE / "playbooks" / "update-all-nodes.yml"))
    tasks = [task for play in plays for task in _tasks(play.get("tasks"))]
    included = [t.get("ansible.builtin.include_role", {}).get("tasks_from") for t in tasks]
    assert "config_adopt" in included
    assert "backend_config_move_report" in str(named(tasks, "Display update summary")["debug"])


def test_the_role_sync_leaves_the_hosts_copy_alone():
    artifacts = _module("deploy_artifacts_23815", ROOT / "autobot-slm-backend" / "services" / "deploy_artifacts.py")
    assert "/config/config.yaml" in artifacts.rsync_artifact_excludes("autobot-backend/")
    assert "/autobot-backend/config/config.yaml" in artifacts.rsync_artifact_excludes("autobot-backend")
    assert "/config/config.yaml" in artifacts.rsync_artifact_excludes("./autobot-backend/")
    assert artifacts.rsync_host_kept_excludes("./") == [f"/{TRACKED}"]
    assert artifacts.rsync_host_kept_excludes("autobot-back") == []
    assert artifacts.rsync_artifact_excludes("autobot_shared/") == artifacts.rsync_artifact_excludes()
    assert artifacts.host_kept_entries("autobot-backend") == {
        PurePosixPath(TRACKED).relative_to("autobot-backend").as_posix()
    }
    orchestrator = _text(ROOT / "autobot-slm-backend" / "services" / "sync_orchestrator.py")
    assert "rsync_artifact_excludes(source_path)" in orchestrator


def test_the_tracked_default_still_has_the_values_hosts_were_given():
    """The move compares a host's copy with this file: see adopt_config_yaml.py before changing a value."""
    assert yaml.safe_load(_text(ROOT / TRACKED)) == {
        "backend": {"llm": {"ollama": {"endpoint": "http://127.0.0.1:11434"}}},
        "infrastructure": {"hosts": {"ollama": "127.0.0.1"}},
    }


@pytest.mark.parametrize(("on_the_volume", "expected"), [(None, "seed"), ("kept", "kept")])
def test_the_docker_seed_is_copied_only_where_the_volume_has_no_list(tmp_path, on_the_volume, expected):
    script = _text(ROOT / "docker" / "backend" / "entrypoint.sh")
    step = re.search(r"^if \[ -f /app/npu_workers\.seed\.yaml.*?^fi$", script, re.MULTILINE | re.DOTALL)
    volume = tmp_path / "config"
    volume.mkdir()
    (tmp_path / "npu_workers.seed.yaml").write_text("seed", encoding="utf-8")
    if on_the_volume is not None:
        (volume / "npu_workers.yaml").write_text(on_the_volume, encoding="utf-8")

    subprocess.run(["sh", "-euc", step.group(0).replace("/app/", f"{tmp_path}/")], check=True)

    assert _text(volume / "npu_workers.yaml") == expected
    assert [path.name for path in volume.iterdir()] == ["npu_workers.yaml"]
    assert "/app/npu_workers.seed.yaml" in _text(ROOT / "docker" / "backend" / "Dockerfile")
