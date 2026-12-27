# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""requirements.yml is a file ansible-galaxy can install, and CI's pinned community.general fits it (#24034).

ansible-galaxy refuses the whole file for one unknown top-level key, and it compares a role's version as exact text, so
a range is never found. Both stopped ``deploy.sh`` before the first download, and nothing showed it.

Limit: whether a listed collection exists on the public server is not checked here. Modules are found by the namespaces
``ansible`` and ``community``: a short name (``ufw``) or an ``ansible.builtin`` name that ansible-core sends on to a
collection (``archive``) is not seen.
"""

import importlib.util
import re

import pytest
import yaml
from repo_tests._ansible_tasks import ansible_yaml_files
from repo_tests._paths import repo_root
from repo_tests._reach import declare

_ROOT = repo_root()
_TREE = "autobot-slm-backend/ansible"
_REQUIREMENTS = _ROOT / _TREE / "requirements.yml"
_SCRIPT = _ROOT / _TREE / "ci_checks/check_community_general_pin.py"
_WORKFLOW = _ROOT / ".github/workflows/ansible-role-facts-test.yml"

_spec = importlib.util.spec_from_file_location("check_community_general_pin", _SCRIPT)
pin_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pin_check)


#: ``ansible.builtin`` ships inside ansible-core and is never installed.
_MODULE = re.compile(r"^\s*(?:- )?((?:ansible|community)\.\w+)\.\w+:", re.MULTILINE)
_RANGE = re.compile(r"[<>=!]=?\d[\w.]*(,[<>=!]=?\d[\w.]*)*")

REACH = declare(
    "ansible-collections-file-lists-used-24034",
    discover=lambda root: ansible_yaml_files(root / _TREE),
    roots=(_TREE,),
    what="Ansible YAML files whose modules name a collection",
    # 405 when declared; pinned because the base has no such declaration to measure yet
    floor=385,
    growth=40,
)


def _used_collections() -> set[str]:
    texts = (path.read_text(encoding="utf-8") for path in REACH.examined(repo_root()))
    return {name for text in texts for name in _MODULE.findall(text)} - {"ansible.builtin"}


def test_the_file_has_only_the_parts_ansible_galaxy_accepts():
    listed = yaml.safe_load(_REQUIREMENTS.read_text(encoding="utf-8"))
    assert set(listed) <= {"collections", "roles"}
    ranged = [role["name"] for role in listed.get("roles") or [] if re.match(r"[<>=!*]", str(role.get("version", "")))]
    assert not ranged, f"a role needs one exact version, not a range: {ranged}"
    for entry in listed["collections"]:
        assert _RANGE.fullmatch(entry["version"]), f"{entry}: a range is written without spaces"


def test_every_collection_a_playbook_uses_is_listed_and_builtin_is_not():
    names = {entry["name"] for entry in yaml.safe_load(_REQUIREMENTS.read_text(encoding="utf-8"))["collections"]}
    used = _used_collections()
    assert {"ansible.posix", "community.general", "community.postgresql"} <= used, "the search finds too little"
    assert used <= names, f"used but not listed: {sorted(used - names)}"
    assert "ansible.builtin" not in names, "it is part of ansible-core, so there is nothing to install"


def _run(tmp_path, *, version="12.6.8", name="general", needs=">=2.17.0", wanted=">=4.0.0,<13.0.0", core="2.17.14"):
    checkout = tmp_path / "checkout"
    (checkout / "meta").mkdir(parents=True)
    (checkout / "galaxy.yml").write_text(f"namespace: community\nname: {name}\nversion: {version}\n", encoding="utf-8")
    (checkout / "meta/runtime.yml").write_text(f"requires_ansible: '{needs}'\n", encoding="utf-8")
    requirements = tmp_path / "requirements.yml"
    listed = {"collections": [{"name": "community.general", "version": wanted}]}
    requirements.write_text(yaml.safe_dump(listed), encoding="utf-8")
    constraints = tmp_path / "ansible-core.txt"
    constraints.write_text(f"# a comment\nansible-core=={core}\n", encoding="utf-8")
    return pin_check.main([str(checkout), str(requirements), str(constraints)])


def test_a_version_the_fleet_could_install_passes(tmp_path):
    assert _run(tmp_path) == 0


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"version": "3.8.0"}, "outside the fleet's range"),
        ({"version": "13.0.0"}, "outside the fleet's range"),
        ({"needs": ">=2.18.0"}, "the fleet runs 2.17.14"),
        ({"name": "docker"}, "not community.general"),
    ],
    ids=["too-old", "too-new", "newer-ansible-core", "another-collection"],
)
def test_any_other_pin_fails(tmp_path, capsys, change, said):
    assert _run(tmp_path, **change) == 1
    assert said in capsys.readouterr().out


def test_the_workflow_installs_a_full_commit_offline_after_the_check():
    steps = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    (step,) = [s for s in steps if "ansible-galaxy" in s.get("run", "")]
    assert re.fullmatch(r"[0-9a-f]{40}", step["env"]["COMMUNITY_GENERAL_COMMIT"])
    run = step["run"]
    assert run.index("check_community_general_pin.py") < run.index("ansible-galaxy")
    install = run[run.index("ansible-galaxy") :]
    assert "--offline" in install and "--no-deps" in install
    assert "ANSIBLE_COLLECTIONS_PATH=" in install, "later steps would look for the collection in ~/.ansible"
