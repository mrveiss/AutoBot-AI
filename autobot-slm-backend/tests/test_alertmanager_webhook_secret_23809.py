# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Alertmanager we install presents the secret the backend's webhook checks (#23809).

The webhook fails closed, and the installed config sent no credential, so the backend refused every alert while the
install reported success. One secret now reaches both sides, as the Prometheus scrape token does (#16375).
"""

import ast
import re
from pathlib import Path

import jinja2
import pytest
import yaml

_SLM = Path(__file__).resolve().parents[1]
_ANSIBLE = _SLM / "ansible"
_MON = _ANSIBLE / "roles" / "monitoring"
_ALL_VARS = _ANSIBLE / "inventory" / "group_vars" / "all.yml"
_BACKEND = _ANSIBLE / "roles" / "backend"
_DELIVERED = "value-under-test"
_CHECK = "check_alertmanager_webhook_credential.yml"
_FILE = "/etc/alertmanager/autobot-webhook-secret"
_CA = "/etc/alertmanager/autobot-ca.pem"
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


def _config(ca_installed: bool = True) -> dict:
    text = (_MON / "templates" / "alertmanager.yml.j2").read_text(encoding="utf-8")
    known = {
        "alertmanager_webhook_url": _URL,
        "alertmanager_webhook_secret_file": _FILE,
        "alertmanager_backend_ca_file": _CA,
        "_alertmanager_backend_ca": {"stat": {"exists": ca_installed}},
    }
    return yaml.safe_load(_render(text, **known))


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


@pytest.mark.parametrize(("ca_installed", "tls"), [(True, {"ca_file": _CA}), (False, None)])
def test_no_webhook_turns_certificate_verification_off(ca_installed: bool, tls: dict | None) -> None:
    """A missing CA file stops Alertmanager from starting, so it is named only where it exists."""
    config = _config(ca_installed)
    settings = [hook["http_config"].get("tls_config") for r in config["receivers"] for hook in r["webhook_configs"]]
    assert len(settings) == 10 and all(setting == tls for setting in settings)
    assert "insecure_skip_verify" not in str(config)


def test_the_ca_file_is_in_place_before_the_config_names_it() -> None:
    tasks = _tasks("alertmanager_credential.yml")
    (copy,) = [i for i, t in enumerate(tasks) if t.get("ansible.builtin.include_tasks") == "backend_ca.yml"]
    assert tasks[copy]["vars"]["backend_ca_dest"] == "{{ alertmanager_backend_ca_file }}"
    assert tasks[-1]["register"] == "_alertmanager_backend_ca" and copy < len(tasks) - 1
    steps = _tasks("alertmanager_config.yml")
    (render,) = [i for i, t in enumerate(steps) if "ansible.builtin.template" in t]
    (credential,) = [
        i for i, t in enumerate(steps) if t.get("ansible.builtin.include_tasks") == "alertmanager_credential.yml"
    ]
    assert credential < render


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
    environment.filters["regex_search"] = lambda v, p: (m := re.search(p, v)) and m.group(0)  # Ansible's filter
    return environment


@pytest.mark.parametrize(
    ("loopback", "variables", "expected"),
    [
        (True, {}, "http://loopback-address:8001"),
        (True, {"monitoring_local_host": "routable-name"}, "http://loopback-address:8001"),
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
    variables["slm_loopback_ipv4"] = "loopback-address"
    variables["unspecified_host_pattern"] = _yaml(_ALL_VARS)["unspecified_host_pattern"]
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


def _decide(
    checksum: str,
    recorded: str = "",
    missing: int | None = None,
    names_file: bool = True,
    unit_recorded: bool = False,
    skips_verification: bool = False,
    loopback: bool = False,
) -> dict[str, bool]:
    """The updater's facts, evaluated from the role's own expressions.

    ``missing`` is the position in the stat loop of a file the host does not have.
    """
    tasks = _tasks("alertmanager_update.yml")
    (stat,) = [t for t in tasks if "ansible.builtin.stat" in t]
    results = [{"stat": {"exists": i != missing, "checksum": checksum}} for i in range(len(stat["loop"]))]
    known = {
        "_alertmanager_installed": {"results": results},
        "_alertmanager_recorded": {"stdout": recorded},
        "_alertmanager_unit_recorded": {"rc": 0 if unit_recorded else 1},
        "_alertmanager_skips_verification": {"rc": 0 if skips_verification else 1},
        "_backend_metrics_on_loopback": loopback,
        "_alertmanager_names_credential": {"rc": 0 if names_file else 1},
        "alertmanager_shipped_config_checksums": _shipped_checksums(),
    }
    facts: dict[str, bool] = {}
    for task in tasks:
        for name, expression in task.get("ansible.builtin.set_fact", {}).items():
            rendered = _environment().from_string(expression).render(**known, **facts)
            facts[name] = {"True": True, "False": False}[rendered.strip()]
    return facts


def _is_ours(checksum: str, recorded: str = "", missing: int | None = None) -> bool:
    return _decide(checksum, recorded, missing)["_alertmanager_config_is_ours"]


def _shipped_checksums() -> list[str]:
    return _yaml(_MON / "defaults" / "main.yml")["alertmanager_shipped_config_checksums"]


def test_an_update_replaces_only_a_config_the_role_wrote() -> None:
    shipped = _shipped_checksums()[0]
    assert _is_ours(shipped)
    assert _is_ours("rendered", recorded="rendered\n")
    assert not _is_ours("edited", recorded="rendered"), "a rendered config that was edited since is kept"
    assert not _is_ours("edited")
    for position in range(3):  # the unit, amtool (an install from elsewhere has none there) and the config
        assert not _is_ours(shipped, missing=position)


def test_the_update_reads_the_files_its_decision_names() -> None:
    (stat,) = [t for t in _tasks("alertmanager_update.yml") if "ansible.builtin.stat" in t]
    assert stat["loop"] == [
        "/etc/systemd/system/alertmanager.service",
        "{{ alertmanager_install_dir }}/amtool",
        "{{ alertmanager_config_dir }}/alertmanager.yml",
    ]
    (names_file,) = [
        t for t in _tasks("alertmanager_update.yml") if t.get("register") == "_alertmanager_names_credential"
    ]
    assert "{{ alertmanager_webhook_secret_file }}" in names_file["ansible.builtin.command"]["argv"]


def _included_when() -> dict[str, object]:
    return {
        task["ansible.builtin.include_tasks"]: task["when"]
        for task in _tasks("alertmanager_update.yml")
        if "ansible.builtin.include_tasks" in task
    }


def test_an_edited_config_is_kept_and_still_gets_a_rotated_secret() -> None:
    facts = _decide("edited", recorded="rendered")
    assert facts == {
        "_alertmanager_is_ours": True,
        "_alertmanager_config_is_ours": False,
        "_alertmanager_sends_unverified": False,
        "_alertmanager_webhook_expected": True,
    }
    assert _included_when() == {
        "alertmanager_config.yml": "_alertmanager_config_is_ours | bool",
        "alertmanager_credential.yml": [
            "_alertmanager_is_ours | bool",
            "not (_alertmanager_config_is_ours | bool)",
            "not (_alertmanager_sends_unverified | bool)",
        ],
    }
    config = [t.get("ansible.builtin.include_tasks") for t in _tasks("alertmanager_config.yml")]
    assert "alertmanager_credential.yml" in config, "a rendered config needs the file as well"


@pytest.mark.parametrize(("loopback", "refused"), [(False, True), (True, False)])
def test_an_edited_config_without_verification_gets_no_secret(loopback: bool, refused: bool) -> None:
    facts = _decide("edited", recorded="rendered", skips_verification=True, loopback=loopback)
    assert facts["_alertmanager_sends_unverified"] is refused
    assert facts["_alertmanager_webhook_expected"] is not refused


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("            insecure_skip_verify: true  # self-signed", True),
        ("tls_config: {insecure_skip_verify: 'true'}", True),
        ("            insecure_skip_verify: false", False),
        ("            # insecure_skip_verify: true", False),
        ("            ca_file: /etc/ca.pem", False),
    ],
)
def test_switched_off_verification_is_seen_in_a_config(line: str, found: bool) -> None:
    (look,) = [t for t in _tasks("alertmanager_update.yml") if t.get("register") == "_alertmanager_skips_verification"]
    options, pattern = look["ansible.builtin.command"]["argv"][1:3]
    assert options == "-qiE"
    assert bool(re.search(pattern.replace("[[:space:]]", r"\s"), line, re.IGNORECASE)) is found


def test_only_a_webhook_that_sends_the_secret_is_checked() -> None:
    assert not _decide("edited", names_file=False)["_alertmanager_webhook_expected"]
    foreign = _decide("edited", missing=1)
    assert not foreign["_alertmanager_is_ours"] and not foreign["_alertmanager_webhook_expected"]


def test_an_install_with_the_same_files_is_ours_only_with_evidence() -> None:
    assert not any(_decide("edited").values()), "the three files alone do not show who installed them"
    assert _decide("edited", unit_recorded=True)["_alertmanager_is_ours"]
    assert not _decide("edited", unit_recorded=True)["_alertmanager_config_is_ours"]
    assert _decide(_shipped_checksums()[0])["_alertmanager_is_ours"]
    recorded = "created_path=/etc/systemd/system/alertmanager.service"
    (look,) = [t for t in _tasks("alertmanager_update.yml") if t.get("register") == "_alertmanager_unit_recorded"]
    assert look["ansible.builtin.command"]["argv"] == ["grep", "-qxF", recorded, "{{ autobot_install_record }}"]
    install = (_MON / "tasks" / "alertmanager.yml").read_text(encoding="utf-8")
    assert 'line: "created_path={{ item.item }}"' in install
    assert recorded.split("=")[1] in _yaml(_MON / "defaults" / "main.yml")["alertmanager_owned_paths"]


def test_the_role_records_what_it_wrote() -> None:
    tasks = _tasks("alertmanager_config.yml")
    (template,) = [i for i, t in enumerate(tasks) if "ansible.builtin.template" in t]
    assert tasks[template]["ansible.builtin.template"]["backup"] is True
    (record,) = [
        i
        for i, t in enumerate(tasks)
        if t.get("ansible.builtin.copy", {}).get("dest") == "{{ alertmanager_config_record }}"
    ]
    assert template < record
    assert "_alertmanager_written_config.stat.checksum" in tasks[record]["ansible.builtin.copy"]["content"]
    commands = [
        t["ansible.builtin.command"]["argv"]
        for t in _tasks("alertmanager_update.yml")
        if "ansible.builtin.command" in t
    ]
    assert ["cat", "{{ alertmanager_config_record }}"] in commands


def _secret_file_task() -> dict:
    (task,) = [
        t
        for t in _tasks("alertmanager_credential.yml")
        if t.get("ansible.builtin.copy", {}).get("dest") == "{{ alertmanager_webhook_secret_file }}"
    ]
    return task


def test_the_secret_file_is_private_and_kept_when_a_run_carries_none() -> None:
    task = _secret_file_task()
    copy = task["ansible.builtin.copy"]
    assert "alertmanager_webhook_secret " in copy["content"]
    assert (copy["mode"], copy["owner"], copy["group"]) == ("0640", "root", "{{ alertmanager_group }}")
    assert task["no_log"] is True
    assert "length > 0" in task["when"][0]


@pytest.mark.parametrize(
    ("restarts", "exists", "written"),
    [(True, True, True), (True, False, True), (False, False, True), (False, True, False)],
)
def test_a_run_without_restarts_keeps_the_secret_the_backend_still_has(
    restarts: bool, exists: bool, written: bool
) -> None:
    decide = _environment().compile_expression(_secret_file_task()["when"][1])
    before = {"stat": {"exists": exists}}
    assert bool(decide(autobot_restart_services=restarts, _alertmanager_secret_before_write=before)) is written


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("plain-token_1.2~3+4/5==", True),
        ('"quoted"', False),
        ("a b", False),
        ("a#b", False),
        ("a$b", False),
        ("a=b", False),
    ],
)
def test_a_secret_the_two_sides_would_read_differently_is_refused(value: str, accepted: bool) -> None:
    (task,) = _yaml(_ANSIBLE / "_shared" / "tasks" / _CHECK)
    environment = _environment()
    environment.tests["match"] = lambda text, pattern: re.match(pattern, text) is not None  # Ansible's test
    allowed = environment.compile_expression(task["ansible.builtin.assert"]["that"])
    assert bool(allowed(alertmanager_webhook_secret=value)) is accepted
    assert "alertmanager_webhook_secret" in task["when"] and "{{" not in task["ansible.builtin.assert"]["fail_msg"]


def test_both_sides_check_the_supplied_secret_first() -> None:
    keep = _yaml(_ANSIBLE / "_shared" / "tasks" / "keep_alertmanager_webhook_credential.yml")
    for tasks in (keep, _tasks("alertmanager_credential.yml")):
        assert Path(tasks[0]["ansible.builtin.import_tasks"]).name == _CHECK


def test_a_full_deploy_reads_the_env_file_the_backend_loads_first() -> None:
    """An env-only update renders only that file, so the other one can hold an older secret."""
    loaded = "{{ backend_code_dir | default(backend_install_dir) }}/.env"
    unit = (_BACKEND / "templates" / "autobot-backend.service.j2").read_text(encoding="utf-8")
    assert f"EnvironmentFile={loaded}\n" in unit
    keeps = [t["vars"] for t in _walk(_yaml(_BACKEND / "tasks" / "main.yml")) if "vars" in t]
    for name in ("webhook_secret_env_files", "scrape_token_env_files"):
        (files,) = [v[name] for v in keeps if name in v]
        assert files == [loaded, "{{ autobot_backend_env_file }}"]


def test_the_cron_only_playbook_installs_no_alertmanager() -> None:
    (play,) = _yaml(_ANSIBLE / "setup-health-check-cron.yml")
    variables = play["roles"][0]["vars"]
    assert variables["monitoring_install_prometheus"] is variables["monitoring_install_alertmanager"] is False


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
    assert len(tasks) == 3
    for task in tasks[1:]:
        assert task["no_log"] is True
        assert "alertmanager_webhook_secret | default('') | trim) | length == 0" in str(task["when"])


@pytest.mark.parametrize(
    ("deployed", "kept"), [("plain", "plain"), ('"quoted"', "quoted"), ("'quoted'", "quoted"), ("\"half'", "\"half'")]
)
def test_a_kept_secret_loses_the_quotes_around_it(deployed: str, kept: str) -> None:
    keep = _yaml(_ANSIBLE / "_shared" / "tasks" / "keep_alertmanager_webhook_credential.yml")[-1]
    environment = _environment()
    environment.filters["regex_replace"] = lambda text, pattern, new: re.sub(pattern, new, text)  # Ansible's filter
    template = environment.from_string(keep["ansible.builtin.set_fact"]["alertmanager_webhook_secret"])
    assert template.render(_webhook_secret_probe={"stdout": deployed}) == kept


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
    assert request["validate_certs"] is True
    assert "alertmanager_backend_ca_file" in request["ca_path"]
    assert post["no_log"] is True
    (read,) = [t for t in tasks if "ansible.builtin.slurp" in t]
    assert read["no_log"] is True


@pytest.mark.parametrize(
    ("status", "message", "allow_undelivered", "passes"),
    [
        (200, "OK", False, True),
        (503, "", False, False),
        (403, "", False, False),
        (200, "OK", True, True),
        (503, "", True, True),
        (403, "", True, False),
        (-1, "Connection refused", True, False),
        (-1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate", True, True),
        (-1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate", False, False),
        (403, "certificate", True, False),
    ],
)
def test_a_refused_webhook_fails_the_play(status: int, message: str, allow_undelivered: bool, passes: bool) -> None:
    """An unverified backend gets no secret: an update reports that, an install fails."""
    check = {"status": status, "msg": message}
    (decide,) = [t for t in _check_block()["block"] if "ansible.builtin.set_fact" in t]
    ((fact, expression),) = decide["ansible.builtin.set_fact"].items()
    unverified = _environment().from_string(expression).render(_alertmanager_webhook_check=check).strip() == "True"
    outcome = _check_block()["block"][-1]
    assert "failed_when" not in outcome and "ignore_errors" not in outcome
    verdict = _environment().compile_expression(outcome["ansible.builtin.assert"]["that"])
    assert (
        bool(
            verdict(
                _alertmanager_webhook_check=check,
                alertmanager_webhook_allow_undelivered=allow_undelivered,
                **{fact: unverified},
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
    first = _check_block()["block"][0]
    assert first["ansible.builtin.assert"]["that"] == "_alertmanager_secret_file.stat.exists"


def test_the_install_ends_with_the_check() -> None:
    flush, last = _tasks("main.yml")[-2:]
    assert flush["ansible.builtin.meta"] == "flush_handlers", "a refusal would drop a pending restart"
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
    (deliver,) = [p for p in plays if "alertmanager_update" in _steps({"tasks": p.get("tasks") or []})]
    steps = [s for s in _steps(deliver) if s != "None"]  # "None": a block or include_tasks (#13767)
    assert steps[-4:] == ["prometheus_config", "flush_handlers", "alertmanager_update", "flush_handlers"]
    # A play whose every host fails ends the run, so the check comes after all the others.
    check = plays[-1]
    assert _steps(check)[:1] == ["alertmanager_webhook_check"]
    assert deliver["hosts"] == check["hosts"] == "monitoring_vm"
    task, _rules_report = check["tasks"]  # the second fails the run for undelivered alert rules (#13767)
    assert task["vars"] == {"alertmanager_webhook_allow_undelivered": True}
    assert task["when"] == "_alertmanager_webhook_expected | default(false) | bool"


def test_the_slm_deploy_checks_once_the_fleet_roles_exist() -> None:
    play = _yaml(_ANSIBLE / "playbooks" / "deploy-slm-manager.yml")[-1]
    assert _steps(play) == [
        "prometheus_config.yml",
        "alertmanager_config.yml",
        "flush_handlers",
        "alertmanager_webhook_check.yml",
    ]
    assert play["tasks"][-1]["vars"] == {"alertmanager_webhook_allow_undelivered": True}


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
