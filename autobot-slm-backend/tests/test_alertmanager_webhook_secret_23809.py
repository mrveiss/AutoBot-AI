# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Alertmanager we install presents the secret the backend's webhook checks (#23809).

The webhook fails closed, and the installed config sent no credential, so the backend refused every alert while the
install reported success. One secret now reaches both sides, as the Prometheus scrape token does (#16375).
"""

import ast
from pathlib import Path

import jinja2
import pytest
import yaml

_SLM = Path(__file__).resolve().parents[1]
_ANSIBLE = _SLM / "ansible"
_MON = _ANSIBLE / "roles" / "monitoring"
_BACKEND = _ANSIBLE / "roles" / "backend"
_DELIVERED = "value-under-test"
_FILE = "/etc/alertmanager/autobot-webhook-secret"
_URL = "https://backend/api/webhook/alertmanager"


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _tasks(name: str) -> list[dict]:
    return _yaml(_MON / "tasks" / name)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _render(text: str, **variables) -> str:
    return jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True).from_string(text).render(**variables)


def _config() -> dict:
    text = (_MON / "templates" / "alertmanager.yml.j2").read_text(encoding="utf-8")
    return yaml.safe_load(_render(text, alertmanager_webhook_url=_URL, alertmanager_webhook_secret_file=_FILE))


def _webhooks_without_credentials(config: dict) -> list[str]:
    return [
        receiver["name"]
        for receiver in config["receivers"]
        for webhook in receiver.get("webhook_configs", [])
        if not (webhook.get("http_config") or {}).get("authorization", {}).get("credentials_file")
    ]


def test_every_webhook_presents_the_secret_file() -> None:
    config = _config()
    webhooks = [hook for receiver in config["receivers"] for hook in receiver["webhook_configs"]]
    assert len(webhooks) == len(config["receivers"]) == 10
    assert _webhooks_without_credentials(config) == []
    assert {hook["http_config"]["authorization"]["credentials_file"] for hook in webhooks} == {_FILE}
    assert {hook["url"] for hook in webhooks} == {_URL}
    # The credential is added to every request the client makes, so it must not follow a redirect elsewhere.
    assert all(hook["http_config"]["follow_redirects"] is False for hook in webhooks)


def test_a_webhook_without_credentials_is_reported() -> None:
    """Control: the receiver shape the config had before."""
    bare = {"receivers": [{"name": "default", "webhook_configs": [{"url": _URL, "send_resolved": True}]}]}
    assert _webhooks_without_credentials(bare) == ["default"]


def test_the_credential_is_not_a_global_default() -> None:
    """``global.http_config`` would send it to every other integration as well, Slack included."""
    assert "http_config" not in _config()["global"]


def _environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.filters["bool"] = bool  # Ansible's filter
    return environment


@pytest.mark.parametrize(
    ("loopback", "variables", "expected"),
    [
        (True, {}, "http://localhost:8001"),
        (False, {"backend_host": "backend-node"}, "https://backend-node:8443"),
        (False, {"infrastructure": {"hosts": {"backend": "backend-node"}}}, "https://backend-node:8443"),
        (
            False,
            {"groups": {"backend": ["b1"]}, "hostvars": {"b1": {"ansible_host": "backend-node"}}},
            "https://backend-node:8443",
        ),
        (False, {}, "https://localhost:8443"),
    ],
)
def test_the_address_follows_the_scrape_topology(loopback: bool, variables: dict, expected: str) -> None:
    defaults = _yaml(_MON / "defaults" / "main.yml")
    variables = {"groups": {}, "hostvars": {}, "monitoring_local_host": "localhost", **variables}
    address = (
        _environment()
        .from_string(defaults["alertmanager_webhook_url"])
        .render(
            _backend_metrics_on_loopback=loopback,
            monitoring_backend_host=_environment().from_string(defaults["monitoring_backend_host"]).render(**variables),
            backend_port=defaults["backend_port"],
            backend_nginx_port=defaults["backend_nginx_port"],
            **variables,
        )
    )
    assert address == f"{expected}/api/webhook/alertmanager"


def _is_ours(unit: bool, config: bool, marker: int, checksum: str) -> bool:
    """The updater's decision, evaluated from the role's own expression."""
    (task,) = [t for t in _tasks("alertmanager_update.yml") if "ansible.builtin.set_fact" in t]
    expression = task["ansible.builtin.set_fact"]["_alertmanager_config_is_ours"]
    rendered = (
        _environment()
        .from_string(expression)
        .render(
            _alertmanager_unit={"stat": {"exists": unit}},
            _alertmanager_installed_config={"stat": {"exists": config, "checksum": checksum}},
            _alertmanager_marker={"rc": marker},
            alertmanager_shipped_config_checksums=_yaml(_MON / "defaults" / "main.yml")[
                "alertmanager_shipped_config_checksums"
            ],
        )
    )
    return {"True": True, "False": False}[rendered.strip()]


def test_an_update_replaces_only_a_config_we_wrote() -> None:
    shipped = _yaml(_MON / "defaults" / "main.yml")["alertmanager_shipped_config_checksums"][0]
    assert _is_ours(True, True, 1, shipped)
    assert _is_ours(True, True, 0, "rendered-earlier")
    assert _is_ours(True, False, 1, "")
    assert not _is_ours(True, True, 1, "edited-by-hand")
    assert not _is_ours(False, True, 1, shipped)
    marker = next(
        t["ansible.builtin.command"]["argv"][2]
        for t in _tasks("alertmanager_update.yml")
        if "ansible.builtin.command" in t
    )
    assert marker in (_MON / "templates" / "alertmanager.yml.j2").read_text(encoding="utf-8")


def test_a_kept_config_still_gets_the_secret_file() -> None:
    (include,) = [t for t in _tasks("alertmanager_update.yml") if "ansible.builtin.include_tasks" in t]
    assert include["vars"] == {"alertmanager_render_config": "{{ _alertmanager_config_is_ours }}"}
    (template,) = [t for t in _tasks("alertmanager_config.yml") if "ansible.builtin.template" in t]
    assert template["when"] == "alertmanager_render_config | bool"
    assert template["ansible.builtin.template"]["backup"] is True


def test_the_secret_file_is_private_and_kept_when_a_run_carries_none() -> None:
    (task,) = [t for t in _tasks("alertmanager_config.yml") if "ansible.builtin.copy" in t]
    copy = task["ansible.builtin.copy"]
    assert copy["dest"] == "{{ alertmanager_webhook_secret_file }}"
    assert (copy["mode"], copy["owner"], copy["group"]) == ("0640", "root", "{{ alertmanager_group }}")
    assert task["no_log"] is True
    assert "length > 0" in task["when"]


@pytest.mark.parametrize("supplied", ["", _DELIVERED])
def test_the_backend_env_carries_the_secret_only_when_there_is_one(supplied: str) -> None:
    lines = (_BACKEND / "templates" / "backend.env.j2").read_text(encoding="utf-8").splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.startswith("{% if alertmanager_webhook_secret"))
    end = next(i for i in range(start, len(lines)) if "{% endif %}" in lines[i])
    text = _render("".join(lines[start : end + 1]), alertmanager_webhook_secret=supplied)
    assert (f"ALERTMANAGER_WEBHOOK_SECRET={supplied}" in text.splitlines()) is bool(supplied)
    assert bool(text.strip()) is bool(supplied)


@pytest.mark.parametrize(
    "path",
    [
        "roles/backend/tasks/main.yml",
        "roles/backend/tasks/env_only.yml",
        "roles/backend_services/tasks/main.yml",
        "playbooks/deploy-backend-env.yml",
    ],
)
def test_every_backend_env_render_keeps_a_deployed_secret(path: str) -> None:
    included = [
        include.get("file") if isinstance(include, dict) else include
        for task in _walk(_yaml(_ANSIBLE / path))
        if (include := task.get("ansible.builtin.include_tasks"))
    ]
    assert sum(str(name).endswith("/keep_alertmanager_webhook_credential.yml") for name in included) == 1


def test_the_keep_task_is_silent_and_never_replaces_a_supplied_secret() -> None:
    tasks = _yaml(_ANSIBLE / "_shared" / "tasks" / "keep_alertmanager_webhook_credential.yml")
    assert len(tasks) == 2
    for task in tasks:
        assert task["no_log"] is True
        assert "alertmanager_webhook_secret | default('') | trim) | length == 0" in str(task["when"])


def _check_block() -> dict:
    (block,) = [t for t in _tasks("alertmanager_webhook_check.yml") if "block" in t]
    return block


def test_the_check_posts_the_secret_and_prints_none() -> None:
    tasks = _check_block()["block"]
    (post,) = [t for t in tasks if "ansible.builtin.uri" in t]
    request = post["ansible.builtin.uri"]
    assert request["url"] == "{{ alertmanager_webhook_url }}"
    assert request["headers"]["Authorization"].startswith("Bearer {{ _alertmanager_installed_secret.content")
    assert request["body"]["alerts"] == []
    assert post["no_log"] is True
    (read,) = [t for t in tasks if "ansible.builtin.slurp" in t]
    assert read["no_log"] is True


@pytest.mark.parametrize(
    ("status", "allow_undelivered", "passes"),
    [
        (200, False, True),
        (503, False, False),
        (403, False, False),
        (200, True, True),
        (503, True, True),
        (403, True, False),
        (-1, True, False),
    ],
)
def test_a_refused_webhook_fails_the_play(status: int, allow_undelivered: bool, passes: bool) -> None:
    outcome = _check_block()["block"][-1]
    assert "failed_when" not in outcome and "ignore_errors" not in outcome
    verdict = _environment().compile_expression(outcome["ansible.builtin.assert"]["that"])
    assert (
        bool(
            verdict(
                _alertmanager_webhook_check={"status": status}, alertmanager_webhook_allow_undelivered=allow_undelivered
            )
        )
        is passes
    )


@pytest.mark.parametrize(
    ("exists", "allow_undelivered", "runs"), [(True, False, True), (True, True, True), (False, True, False)]
)
def test_an_undelivered_secret_skips_the_check_only_where_allowed(
    exists: bool, allow_undelivered: bool, runs: bool
) -> None:
    conditions = _check_block()["when"]
    assert "alertmanager_webhook_verify | bool" in conditions
    (condition,) = [c for c in conditions if "alertmanager_webhook_allow_undelivered" in c]
    decide = _environment().compile_expression(condition)
    known = {"_alertmanager_secret_file": {"stat": {"exists": exists}}}
    assert bool(decide(alertmanager_webhook_allow_undelivered=allow_undelivered, **known)) is runs


def test_an_install_fails_without_a_secret() -> None:
    defaults = _yaml(_MON / "defaults" / "main.yml")
    assert defaults["alertmanager_webhook_verify"] is True
    assert defaults["alertmanager_webhook_allow_undelivered"] is False
    assert defaults["alertmanager_render_config"] is True
    first = _check_block()["block"][0]
    assert first["ansible.builtin.assert"]["that"] == "_alertmanager_secret_file.stat.exists"


def test_the_install_ends_with_the_check() -> None:
    last = _tasks("main.yml")[-1]
    assert last["ansible.builtin.include_tasks"] == "alertmanager_webhook_check.yml"
    assert last["when"] == "monitoring_install_alertmanager | bool"
    assert "alertmanager_config.yml" in [t.get("ansible.builtin.include_tasks") for t in _tasks("alertmanager.yml")]


def _steps(play: dict) -> list[str]:
    """Each task of a play as the role file it runs, or the meta action."""
    return [
        str(task.get("ansible.builtin.include_role", {}).get("tasks_from") or task.get("ansible.builtin.meta"))
        for task in play["tasks"]
    ]


def test_the_updater_delivers_then_restarts_then_checks() -> None:
    plays = _yaml(_ANSIBLE / "playbooks" / "update-all-nodes.yml")
    (deliver,) = [i for i, p in enumerate(plays) if "alertmanager_update" in _steps({"tasks": p.get("tasks") or []})]
    (check,) = [
        i for i, p in enumerate(plays) if "alertmanager_webhook_check" in _steps({"tasks": p.get("tasks") or []})
    ]
    steps = _steps(plays[deliver])
    assert (
        steps.index("prometheus_config") < steps.index("alertmanager_update") < steps.index("flush_handlers")
    ), "the check would ask an Alertmanager that has not read its new config"
    assert deliver < check
    assert plays[deliver]["hosts"] == plays[check]["hosts"] == "monitoring_vm"
    (task,) = plays[check]["tasks"]
    assert task["vars"] == {"alertmanager_webhook_allow_undelivered": True}
    assert task["when"] == "_alertmanager_config_is_ours | default(false) | bool"


def test_the_slm_generates_and_delivers_the_secret() -> None:
    """Read from the source: other tests replace ``services.ansible_secrets`` in sys.modules."""
    from services.generated_system_secrets import ALERTMANAGER_WEBHOOK_SECRET

    key = "alertmanager_webhook_secret"
    assert (ALERTMANAGER_WEBHOOK_SECRET.key, ALERTMANAGER_WEBHOOK_SECRET.mirror_to_vault) == (key, True)
    tree = ast.parse((_SLM / "services" / "ansible_secrets.py").read_text(encoding="utf-8"))
    (mapping,) = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_SECRET_TO_ANSIBLE_VAR"
    ]
    assert ast.literal_eval(mapping)[key] == key
    startup = ast.parse((_SLM / "main.py").read_text(encoding="utf-8"))
    (seed,) = [n for n in ast.walk(startup) if getattr(n, "name", "") == "_seed_generated_secrets"]
    assert "ensure_alertmanager_webhook_secret" in {n.id for n in ast.walk(seed) if isinstance(n, ast.Name)}
