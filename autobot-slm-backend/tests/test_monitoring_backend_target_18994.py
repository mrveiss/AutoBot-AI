# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The backend scrape target is an address to connect to, never the one the backend listens on (#18994).

``update-all-nodes.yml`` loads ``playbooks/vars/backend-env.yml`` on a backend host, whose ``backend_host`` is the
bind-all listen address, and ``include_vars`` keeps it for the rest of the run. The monitoring play then rendered
the scrape target from it, and TLS verification refused the target: no certificate names a bind-all address.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jinja2
import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_ROLE = _ANSIBLE / "roles" / "monitoring"


def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


_DEFAULTS = _yaml(_ROLE / "defaults" / "main.yml")
_ALL_VARS = _yaml(_ANSIBLE / "inventory" / "group_vars" / "all.yml")
#: The listen address the updater leaves in ``backend_host``, read from the file it loads.
_UPDATER_LISTEN_HOST = _yaml(_ANSIBLE / "playbooks" / "vars" / "backend-env.yml")["backend_host"]
_FLEET = {"groups": {"backend": ["b1"]}, "hostvars": {"b1": {"ansible_host": "backend-node"}}}


def _env(undefined: type[jinja2.Undefined] = jinja2.StrictUndefined) -> jinja2.Environment:
    env = jinja2.Environment(undefined=undefined, trim_blocks=True, lstrip_blocks=True)
    env.filters["bool"] = bool  # Ansible's filter
    env.filters["regex_search"] = lambda v, p: (m := re.search(p, v)) and m.group(0)  # Ansible's filter
    env.filters["to_json"] = json.dumps  # Ansible's filter (#24628)
    return env


def _backend_host(**variables) -> str:
    known = {
        "groups": {},
        "hostvars": {},
        "monitoring_local_host": _ALL_VARS["monitoring_local_host"],
        "unspecified_host_pattern": _ALL_VARS["unspecified_host_pattern"],
        **variables,
    }
    return _env().from_string(_DEFAULTS["monitoring_backend_host"]).render(**known)


def test_the_distributed_scrape_target_is_not_the_listen_address() -> None:
    text = (_ROLE / "templates" / "prometheus.yml.j2").read_text(encoding="utf-8")
    rendered = (
        _env(jinja2.ChainableUndefined)  # the template defaults the role's facts, which no task set here
        .from_string(text)
        .render(
            monitoring_backend_host=_backend_host(backend_host=_UPDATER_LISTEN_HOST, **_FLEET),
            backend_port=_DEFAULTS["backend_port"],
            backend_nginx_port=_DEFAULTS["backend_nginx_port"],
            prometheus_port=_DEFAULTS["prometheus_port"],
            node_exporter_port=_DEFAULTS["node_exporter_port"],
            prometheus_scrape_interval="15s",
            prometheus_evaluation_interval="15s",
            prometheus_config_dir="/etc/prometheus",
            monitoring_install_alertmanager=False,
            monitoring_local_host=_ALL_VARS["monitoring_local_host"],
            redis_host="db-node",
            groups={},
        )
    )
    (job,) = [j for j in yaml.safe_load(rendered)["scrape_configs"] if j["job_name"] == "autobot-backend"]
    assert job["static_configs"][0]["targets"] == [f"backend-node:{_DEFAULTS['backend_nginx_port']}"]
    assert job["scheme"] == "https"
    assert "insecure_skip_verify" not in rendered


# Listen addresses as test input, nothing is bound to them.
@pytest.mark.parametrize("listen", ["0.0.0.0", "::", "[::]", "0:0:0:0:0:0:0:0", "", " "])  # nosec B104
def test_a_bind_all_or_empty_value_is_passed_over(listen: str) -> None:
    assert _backend_host(backend_host=listen, **_FLEET) == "backend-node"


def test_a_dialable_backend_host_is_kept() -> None:
    assert _backend_host(backend_host="other-node", **_FLEET) == "other-node"


def test_without_a_dialable_inventory_address_the_local_name_is_used() -> None:
    local = _ALL_VARS["monitoring_local_host"]
    assert _backend_host(backend_host=_UPDATER_LISTEN_HOST) == local
    wildcard = {"groups": {"backend": ["b1"]}, "hostvars": {"b1": {"ansible_host": _UPDATER_LISTEN_HOST}}}
    assert _backend_host(backend_host=_UPDATER_LISTEN_HOST, **wildcard) == local
