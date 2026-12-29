# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Restart, operate and stop take a role's units from its manifest, not from tables of their own (#16025)."""

import ast
import json
from collections import Counter
from pathlib import Path

import pytest
import yaml

from services import manifest_units as mu
from services.purge_playbook import purge_playbook_text

_SLM = Path(__file__).resolve().parents[1]

#: Orchestrated units no role manifest declares, and why.
_NO_MANIFEST_UNIT = {
    "autobot-coordinator": "installed by the distributed_setup role, which is not an SLM role",
    "autobot-frontend": "installed by no role (#12767, #23862)",
}


class _Loaded:
    def __init__(self, manifests):
        self._manifests = manifests

    def load_all(self):
        return self._manifests


@pytest.fixture
def no_manifests(monkeypatch):
    monkeypatch.setattr(mu, "get_manifest_loader", lambda: _Loaded({}))


@pytest.fixture
def without(monkeypatch):
    """Drop one manifest from the real set, as a file that does not parse would."""
    manifests = dict(mu.get_manifest_loader().load_all())

    def _drop(name):
        del manifests[name]
        monkeypatch.setattr(mu, "get_manifest_loader", lambda: _Loaded(manifests))

    return _drop


def test_a_component_sync_restarts_the_units_it_always_did_and_the_agents_real_one():
    table, gaps = mu.component_restart_table("autobot-slm-backend")
    assert not gaps
    assert table == {
        "autobot-backend": ["autobot-backend"],
        "autobot-slm-backend": ["autobot-slm-backend"],
        "autobot-frontend": ["nginx"],
        "autobot-slm-frontend": ["nginx"],
        "autobot_shared": [
            "autobot-backend",
            "autobot-ai-stack",
            "autobot-celery",
            "autobot-celery-beat",
            "autobot-npu-worker",
            "autobot-playwright",  # its egress proxy runs the shared code (#16562); autobot-vnc runs none of it
            "autobot-slm-backend",
        ],
        "autobot-ai-stack": ["autobot-chromadb", "autobot-ai-stack"],
        "autobot-npu-worker": ["autobot-npu-worker"],
        "autobot-browser-worker": ["autobot-playwright", "autobot-vnc"],
        "autobot-slm-agent": ["slm-agent"],
    }


def test_the_slm_names_its_own_unit_the_way_its_manifest_does():
    assert mu.service_unit("slm-backend") == "autobot-slm-backend"


def test_without_manifests_only_the_slm_itself_can_be_restarted(no_manifests):
    table, gaps = mu.component_restart_table("autobot-slm-backend")
    assert {component: units for component, units in table.items() if units} == {
        "autobot-slm-backend": ["autobot-slm-backend"],
        "autobot_shared": ["autobot-slm-backend"],
    }
    assert set(gaps) == set(table) - {"autobot-slm-backend"}


def test_one_unusable_manifest_costs_only_its_own_role_the_restart(without):
    without("autobot-npu-worker")
    table, gaps = mu.component_restart_table("autobot-slm-backend")
    assert gaps == {"autobot_shared": ["npu-worker"], "autobot-npu-worker": ["npu-worker"]}
    assert table["autobot_shared"][0] == "autobot-backend"
    assert table["autobot_shared"][-1] == "autobot-slm-backend"
    assert "npu-worker" not in mu.released_units_by_role(["redis", "npu-worker"])
    assert "redis" in mu.released_units_by_role(["redis", "npu-worker"])


def test_a_role_whose_manifest_names_no_unit_is_a_gap_too(monkeypatch):
    """The slm-frontend manifest of an earlier release."""
    manifests = mu.get_manifest_loader().load_all()
    old = manifests["autobot-slm-frontend"].model_copy(update={"services": []})
    monkeypatch.setattr(mu, "get_manifest_loader", lambda: _Loaded({**manifests, "autobot-slm-frontend": old}))
    table, gaps = mu.component_restart_table("autobot-slm-backend")
    assert table["autobot-slm-frontend"] == [] and gaps == {"autobot-slm-frontend": ["slm-frontend"]}


def test_an_unknown_unit_is_empty_or_refused_never_guessed(no_manifests):
    assert mu.service_unit("backend") == ""
    with pytest.raises(mu.RoleUnitsUnknownError):
        mu.released_role_units("backend")


@pytest.mark.parametrize(
    ("role", "units"),
    [
        ("backend", ["autobot-backend", "autobot"]),  # celery and beat belong to their own roles
        ("celery", ["autobot-celery"]),
        ("scheduler", ["autobot-celery-beat"]),
        ("chromadb", ["autobot-chromadb"]),
        ("slm-agent", ["slm-agent", "autobot-agent"]),
        ("redis", ["redis-stack-server", "redis-server", "redis"]),
        ("monitoring", ["prometheus", "grafana-server", "node_exporter"]),
        ("vnc", ["vnc-server", "vnc-websockify"]),
        ("llm", ["ollama"]),
        ("browser-automation", ["autobot-playwright", "autobot-vnc", "playwright-server", "browser-automation"]),
    ],
)
def test_a_released_role_stops_its_own_units(role, units):
    assert mu.released_role_units(role) == units


def test_a_unit_another_role_also_uses_keeps_running():
    """nginx serves the SLM's own pages too, and postgresql holds the SLM database."""
    assert mu.released_role_units("frontend") == ["autobot-frontend"]
    assert mu.released_role_units("postgres") == []


@pytest.mark.parametrize(
    ("released", "kept", "units"),
    [
        ("autobot-llm-cpu", {"autobot-llm-gpu"}, []),
        ("autobot-llm-gpu", {"backend", "llm"}, []),
        ("autobot-llm-cpu", {"backend"}, ["ollama"]),
        ("browser-automation", {"browser-service"}, ["playwright-server", "browser-automation"]),
        ("backend", {"celery", "no-such-role"}, ["autobot-backend", "autobot"]),
    ],
)
def test_a_unit_a_kept_role_runs_too_is_not_stopped(released, kept, units):
    """Both LLM roles run the one ollama of the node."""
    assert mu.released_role_units(released, kept) == units


def test_a_shared_unit_keeps_running_when_the_other_roles_manifest_is_gone(without):
    without("autobot-slm-frontend")
    without("autobot-slm-database")
    assert mu.released_role_units("frontend") == ["autobot-frontend"]
    assert mu.released_role_units("postgres") == []


def test_the_shared_units_are_those_more_than_one_manifest_declares():
    declared = Counter(
        unit
        for manifest in mu.get_manifest_loader().load_all().values()
        for unit in set(mu.systemd_units(manifest.role, manifest, True, include_optional=True))
    )
    assert {unit for unit, count in declared.items() if count > 1} == mu._HOST_UNITS


def test_the_tts_port_is_the_same_in_its_three_places():
    manifest = mu.get_manifest_loader().load_all()["autobot-tts-worker"]
    role = yaml.safe_load((_SLM / "ansible/roles/tts-worker/defaults/main.yml").read_text(encoding="utf-8"))
    assert [p.port for p in manifest.ports] == [manifest.role_health["tts-worker"].port] == [role["tts_port"]]


def test_the_purge_playbook_carries_the_units_it_is_given():
    units = {"redis": ["redis-stack-server"], "vnc": ["vnc-server", "vnc-websockify"]}
    play = yaml.safe_load(purge_playbook_text(units))[0]
    assert play["vars"]["role_service_map"] == units
    assert json.dumps(units, sort_keys=True) in purge_playbook_text(units)


def test_the_purge_template_holds_no_table_of_its_own():
    """It is YAML inside a string, so the walk over dict literals below does not see one."""
    play = yaml.safe_load(purge_playbook_text({}))[0]
    assert set(play["vars"]) == {"purge_roles", "role_service_map", "role_data_dirs"}
    assert play["vars"]["role_service_map"] == {}


def _tree(rel: str) -> ast.Module:
    return ast.parse((_SLM / rel).read_text(encoding="utf-8"))


def test_the_orchestrator_names_no_unit_a_manifest_could():
    literals = {
        kw.value.value
        for node in ast.walk(_tree("services/service_orchestrator.py"))
        if isinstance(node, ast.Call)
        for kw in node.keywords
        if kw.arg == "systemd_service" and isinstance(kw.value, ast.Constant)
    }
    assert literals == set(_NO_MANIFEST_UNIT)


@pytest.mark.parametrize(
    "rel", ["api/code_sync.py", "services/blue_green.py", "services/purge_playbook.py", "services/reconciler.py"]
)
def test_no_other_table_of_units_per_role(rel):
    """A dict that maps a name to a list with a manifest's unit in it is a second source, wherever it stands."""
    units = {
        unit
        for manifest in mu.get_manifest_loader().load_all().values()
        for unit in mu.systemd_units(manifest.role, manifest, True, include_optional=True)
    }
    found = [
        (node.lineno, element.value)
        for node in ast.walk(_tree(rel))
        if isinstance(node, ast.Dict)
        for value in node.values
        if isinstance(value, (ast.List, ast.Tuple, ast.Set))
        for element in value.elts
        if isinstance(element, ast.Constant) and element.value in units
    ]
    assert not found, f"{rel} names units a manifest declares: {found}"
