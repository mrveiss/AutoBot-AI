# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MCP tracker has its own named Redis database and takes it from the shared settings (#19389)."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404  # fixed argv

import pytest
from repo_tests._paths import repo_root

from autobot_shared.redis_management.types import DECLARED_DATABASES

_TRACKER = repo_root() / "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker"
_SETTINGS = {
    "MCP_TRACKER_REDIS_DB": "mcp_tracker",
    "MCP_TRACKER_REDIS_KNOWLEDGE_DB": "knowledge",
    "MCP_TRACKER_REDIS_MAIN_DB": "main",
    "MCP_TRACKER_REDIS_AUDIT_DB": "audit",
}
#: Stand-in numbers and endpoint: what the code is given, not what a deployment uses.
_ENV = {
    "AUTOBOT_REDIS_HOST": "redis.example",
    "AUTOBOT_REDIS_PORT": "1234",
    "MCP_TRACKER_REDIS_DB": "3",
    "MCP_TRACKER_REDIS_AUDIT_DB": "4",
}
_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def test_the_tracker_database_is_declared_and_is_not_the_audit_database() -> None:
    numbers = list(DECLARED_DATABASES.values())
    assert numbers.count(DECLARED_DATABASES["mcp_tracker"]) == 1
    assert DECLARED_DATABASES["mcp_tracker"] != DECLARED_DATABASES["audit"]


def test_the_shell_wrapper_derives_every_number_from_the_yaml(tmp_path) -> None:
    bash = shutil.which("bash")
    assert bash, "bash is required to check redis-env.sh"
    printed = " ".join(f'"${name}"' for name in _SETTINGS)
    script = f'source "{_TRACKER / "redis-env.sh"}" >/dev/null && printf "%s\\n" {printed}'
    env = {"PATH": "/usr/bin:/bin", "PROJECT_ROOT": str(tmp_path)}  # never the repository: no local .env is read
    done = subprocess.run(  # nosec B603  # fixed argv
        [bash, "-c", script], env=env, capture_output=True, text=True, timeout=30, encoding="utf-8", check=True
    )
    assert done.stdout.split() == [str(DECLARED_DATABASES[name]) for name in _SETTINGS.values()]


def _node_run(body: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    script = f"const c = require({json.dumps(str(_TRACKER / 'connection.cjs'))});\n{body}"
    return subprocess.run(  # nosec B603  # fixed argv
        [shutil.which("node"), "-e", script],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
        check=True,
    )


@_node
@pytest.mark.parametrize(
    ("call", "missing"),
    [("c.redisSocket()", "AUTOBOT_REDIS_HOST"), ("c.redisDatabase('mcp_tracker')", "MCP_TRACKER_REDIS_DB")],
)
def test_a_missing_setting_is_named_and_nothing_is_guessed(call: str, missing: str) -> None:
    done = _node_run(f"try {{ {call}; console.log('no error'); }} catch (e) {{ console.log(e.message); }}", {})
    assert done.stdout.startswith(f"{missing} is not set")


def _warning_run(keys_left: int) -> tuple[list, str]:
    """Run the old-database check against a recording stand-in: (calls it received, what it printed)."""
    body = f"""
const calls = [];
const createClient = (options) => ({{
  on: () => {{}},
  connect: async () => calls.push(['connect', options.database]),
  exists: async (keys) => {{ calls.push(['exists', keys.includes('tasks:all')]); return {keys_left}; }},
  quit: async () => calls.push(['quit']),
}});
c.warnIfKeysNotMoved(createClient).then(() => console.log(JSON.stringify(calls)));
"""
    done = _node_run(body, _ENV)
    return json.loads(done.stdout), done.stderr


@_node
def test_the_client_options_carry_the_password_and_tls_and_the_shown_socket_does_not(tmp_path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("deployment", encoding="utf-8")
    env = {
        **_ENV,
        "AUTOBOT_REDIS_PASSWORD": "not-a-real-one",  # pragma: allowlist secret
        "AUTOBOT_TLS_CA_PATH": str(ca),
    }
    env |= {"AUTOBOT_REDIS_TLS_ENABLED": "true", "AUTOBOT_REDIS_TLS_PORT": "2345"}
    done = _node_run("console.log(JSON.stringify([c.redisClientOptions(3), c.redisSocket()]));", env)
    options, shown = json.loads(done.stdout)
    assert options["password"] == env["AUTOBOT_REDIS_PASSWORD"]
    assert options["socket"] == {"host": "redis.example", "port": 2345, "tls": True, "ca": "deployment"}
    assert shown == {"host": "redis.example", "port": 2345}


def test_the_password_goes_to_a_private_file_and_not_to_the_client_config(tmp_path) -> None:
    bash = shutil.which("bash")
    assert bash, "bash is required to check redis-env.sh"
    target = tmp_path / "redis.env"
    password = 'a "b" $c `d` \\e'
    script = f'source "{_TRACKER / "redis-env.sh"}" >/dev/null && tracker_write_env_file "{target}" && tracker_env_json'
    env = {"PATH": "/usr/bin:/bin", "PROJECT_ROOT": str(tmp_path), "REDIS_PASSWORD": password}
    done = subprocess.run(  # nosec B603  # fixed argv
        [bash, "-c", script], env=env, capture_output=True, text=True, timeout=30, encoding="utf-8", check=True
    )
    assert target.stat().st_mode & 0o777 == 0o600
    assert "PASSWORD" not in done.stdout
    assert json.loads("{" + done.stdout + "}")["MCP_TRACKER_REDIS_DB"] == str(DECLARED_DATABASES["mcp_tracker"])
    read_back = subprocess.run(  # nosec B603  # fixed argv
        [bash, "-c", f'source "{target}" && printf %s "$AUTOBOT_REDIS_PASSWORD"'],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
        check=True,
    )
    assert read_back.stdout == password


def test_a_settings_file_that_could_not_be_written_leaves_the_old_one(tmp_path) -> None:
    target = tmp_path / "redis.env"
    target.write_text("working", encoding="utf-8")
    failing = "printf() { return 1; }; "
    printed = _shell(tmp_path, f'{failing}tracker_write_env_file "{target}" || echo refused')
    assert (printed.strip(), target.read_text(encoding="utf-8")) == ("refused", "working")


def test_no_installer_writes_the_password_into_a_unit_or_config() -> None:
    for name in ("install.sh", "production-install.sh", "claude-config.sh"):
        lines = (_TRACKER / name).read_text(encoding="utf-8").splitlines()
        assert not [line for line in lines if "PASSWORD}" in line or "PASSWORD=" in line]


@_node
def test_keys_left_in_the_old_database_are_reported_and_only_read() -> None:
    calls, printed = _warning_run(2)
    assert calls == [["connect", 4], ["exists", True], ["quit"]]
    assert "2 tracker key(s)" in printed and "DB 4" in printed and "DB 3" in printed


@_node
def test_an_old_database_without_tracker_keys_is_silent() -> None:
    _, printed = _warning_run(0)
    assert printed == ""


@_node
@pytest.mark.parametrize(
    ("value", "port"),
    [("", 1234), ("false", 1234), ("0", 1234), ("off", 1234), ("TRUE", 2345), ("1", 2345), ("yes", 2345)],
)
def test_tls_is_on_or_off_only_when_the_value_says_so(value: str, port: int) -> None:
    env = {**_ENV, "AUTOBOT_REDIS_TLS_PORT": "2345", "AUTOBOT_REDIS_TLS_ENABLED": value}
    assert json.loads(_node_run("console.log(JSON.stringify(c.redisSocket()));", env).stdout)["port"] == port


@_node
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"AUTOBOT_REDIS_TLS_ENABLED": "ture"}, "AUTOBOT_REDIS_TLS_ENABLED must be"),
        (
            {"AUTOBOT_REDIS_TLS_ENABLED": "true"},
            "AUTOBOT_REDIS_TLS_PORT is not set: set AUTOBOT_REDIS_TLS_PORT in .env",
        ),
    ],
)
def test_an_unclear_tls_value_or_a_missing_tls_port_is_an_error(env: dict, expected: str) -> None:
    body = "try { c.redisSocket(); console.log('no error'); } catch (e) { console.log(e.message); }"
    assert _node_run(body, {**_ENV, **env}).stdout.startswith(expected)


@_node
@pytest.mark.parametrize("check", ["warnIfKeysNotMoved", "pingRedis"])
def test_a_check_tries_to_connect_only_once(check: str) -> None:
    body = """
let socket;
const createClient = (options) => {
  socket = options.socket;
  return { on: () => {}, connect: async () => {}, exists: async () => 0, ping: async () => {}, quit: async () => {} };
};
c.CHECK(createClient).then(() => console.log(JSON.stringify(socket.reconnectStrategy)));
"""
    assert _node_run(body.replace("CHECK", check), _ENV).stdout.strip() == "false"


def _shell(tmp_path, body: str, env: dict[str, str] | None = None) -> str:
    """Run *body* with the tracker's shell files sourced, in a project root that is *tmp_path*."""
    bash = shutil.which("bash")
    assert bash, "bash is required to check the tracker's shell files"
    sourced = f'source "{_TRACKER / "redis-env.sh"}" >/dev/null && source "{_TRACKER / "claude-config.sh"}"'
    return subprocess.run(  # nosec B603  # fixed argv
        [bash, "-c", f"umask 022\n{sourced} || exit 1\n{body}"],
        env={"PATH": "/usr/bin:/bin", "PROJECT_ROOT": str(tmp_path), **(env or {})},
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
        check=True,
    ).stdout


@pytest.mark.parametrize(
    ("name", "other"), [("REDIS_HOST", "AUTOBOT_REDIS_HOST"), ("REDIS_PORT", "AUTOBOT_REDIS_PORT")]
)
def test_the_bare_endpoint_name_wins_as_in_the_platform_client(tmp_path, name: str, other: str) -> None:
    env = {name: "7001", other: "7002"}
    assert _shell(tmp_path, f'printf %s "${other}"', env) == "7001"


def test_the_logs_the_installer_creates_are_under_the_root_the_tracker_reads(tmp_path) -> None:
    printed = _shell(tmp_path, 'printf "%s\\n" "$MCP_TRACKER_PROJECT_ROOT" "$MCP_TRACKER_LOG_DIR"').split()
    assert printed == [str(tmp_path), str(tmp_path / "data" / "logs")]


def _configure(tmp_path, config, before: str = "") -> str:
    return _shell(tmp_path, f'{before}tracker_configure_claude "{config}" node server.js')


def _private(path) -> bool:
    return path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
def test_an_updated_client_config_and_its_spare_files_are_private(tmp_path) -> None:
    config, backup = tmp_path / "config.json", tmp_path / "config.json.backup"
    env = {"ADDED_BY_HAND": "kept", "AUTOBOT_REDIS_TLS_ENABLED": "true"}
    old = {"mcpServers": {"other": {}, "autobot-tracker": {"env": env}}}
    for path in (config, backup):
        path.write_text(json.dumps(old), encoding="utf-8")
        path.chmod(0o644)
    _configure(tmp_path, config)
    assert _private(config) and _private(backup)
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert set(servers) == {"other", "autobot-tracker"}
    assert servers["autobot-tracker"]["env"]["ADDED_BY_HAND"] == "kept"
    assert "AUTOBOT_REDIS_TLS_ENABLED" not in servers["autobot-tracker"]["env"], "no longer set, so no longer there"
    assert servers["autobot-tracker"]["command"] == "node"


def test_a_new_client_config_is_private(tmp_path) -> None:
    config = tmp_path / "config.json"
    _configure(tmp_path, config)
    assert _private(config)
    assert "autobot-tracker" in json.loads(config.read_text(encoding="utf-8"))["mcpServers"]


def test_without_jq_an_existing_client_config_is_not_touched(tmp_path) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"mcpServers": {"other": {}}}', encoding="utf-8")
    no_jq = 'command() { [ "$2" = jq ] && return 1; builtin command "$@"; }; '
    printed = _configure(tmp_path, config, no_jq)
    assert config.read_text(encoding="utf-8") == '{"mcpServers": {"other": {}}}'
    assert '"autobot-tracker"' in printed


@pytest.mark.parametrize("section", ["### Manual Testing", "**Service won't start**"])
def test_each_redis_diagnostic_of_the_readme_runs_the_checked_in_script(section: str) -> None:
    """Each section on its own: a count over the whole file passes with one of them broken."""
    readme = (_TRACKER / "README.md").read_text(encoding="utf-8")
    assert "$AUTOBOT_REDIS_" not in readme, "a command reads a setting the reader's shell does not hold"
    block = readme.split(section, 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    lines = block.splitlines()
    told = next(at for at, line in enumerate(lines) if line.startswith("#") and "Redis connection" in line)
    assert lines[told + 1] == "bash check-redis.sh"
    assert (_TRACKER / "check-redis.sh").is_file()


def _check_redis(tmp_path, settings_file: str) -> str:
    """Run a copy of the diagnostic beside *settings_file*, with a ``node`` that prints what it was given."""
    bash = shutil.which("bash")
    assert bash, "bash is required to check check-redis.sh"
    shutil.copy(_TRACKER / "check-redis.sh", tmp_path)
    setting = 'AUTOBOT_REDIS_HOST="from-the-installation"\n'
    exported = "export AUTOBOT_REDIS_HOST\n" if settings_file == "redis-env.sh" else ""
    (tmp_path / settings_file).write_text(setting + exported, encoding="utf-8")
    node = tmp_path / "node"
    shown = '"$AUTOBOT_REDIS_HOST" "${REDIS_PASSWORD:-none}" "${AUTOBOT_REDIS_TLS_ENABLED:-unset}"'
    node.write_text(f'#!/bin/sh\nprintf "%s\\n" {shown}\n', encoding="utf-8")
    node.chmod(0o755)
    inherited = {"REDIS_PASSWORD": "unrelated", "AUTOBOT_REDIS_TLS_ENABLED": "true"}  # pragma: allowlist secret
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", **inherited}
    return subprocess.run(  # nosec B603  # fixed argv
        [bash, str(tmp_path / "check-redis.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
        check=True,
    ).stdout


def test_a_scripted_installation_is_checked_with_its_own_settings_only(tmp_path) -> None:
    printed = _check_redis(tmp_path, "redis.env").splitlines()
    assert printed[:3] == ["from-the-installation", "none", "unset"]


def test_a_manual_installation_is_checked_with_the_derived_settings(tmp_path) -> None:
    printed = _check_redis(tmp_path, "redis-env.sh").splitlines()
    assert printed[:3] == ["from-the-installation", "unrelated", "true"]
