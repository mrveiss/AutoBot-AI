# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The post-commit hook takes the SLM's address from the node's configuration and states none itself (#14836)."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_HOOKS = repo_root() / "autobot-infrastructure/shared/scripts/hooks"
_HOOK = _HOOKS / "slm-post-commit"
#: An IPv4 address, or a URL with a port written as a number.
_ENDPOINT = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|http://[^\s\"'/]*:\d+|https://[^\s\"'/]*:\d+")

_KEY = "test-internal-key"  # pragma: allowlist secret
_SECRETS = {"agent-secrets.env": f"# Managed by Ansible\nAUTOBOT_INTERNAL_API_KEY={_KEY}\n"}

#: Stands in for curl: records what it is asked to send, and answers as the SLM server does.
_CURL = """#!/bin/bash
printf '%s\\n' "$@" >> "$CURL_LOG"
for arg in "$@"; do case "$arg" in @*) cat "${arg#@}" >> "$CURL_LOG.headers";; esac; done
case "$*" in *code-sync/notify*) echo '{"success": true}';; esac
"""


def stated_endpoints(text: str) -> list[str]:
    return _ENDPOINT.findall(text)


def test_no_hook_states_an_address() -> None:
    hooks = [p for p in _HOOKS.iterdir() if p.is_file() and not p.name.endswith(".py")]
    assert _HOOK in hooks
    assert {p.name: found for p in hooks if (found := stated_endpoints(p.read_text(encoding="utf-8")))} == {}


def test_a_stated_address_is_reported() -> None:
    """Control: the forms the hook used before."""
    before = 'A="${A:-http://localhost:8000}"\nB="${B:-http://' + ".".join(["192", "0", "2", "1"]) + ':8000}"\n'
    assert len(stated_endpoints(before)) == 2
    assert stated_endpoints('A="http://localhost:$SLM_NOTIFY_PORT"\n') == []


def _run_hook(
    tmp_path: Path, config: dict[str, str], node_id: str = "node-1"
) -> tuple[subprocess.CompletedProcess, str]:
    """Run the hook in a repository of its own, with *config* files and a curl that only records."""
    bash, git = shutil.which("bash"), shutil.which("git")
    if bash is None or git is None:
        pytest.skip("bash or git unavailable")
    tools, repo, log = tmp_path / "bin", tmp_path / "repo", tmp_path / "curl.log"
    tools.mkdir()
    repo.mkdir()
    log.touch()
    (tools / "curl").write_text(_CURL, encoding="utf-8")
    (tools / "curl").chmod(0o755)
    for name, text in config.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    env = {
        "PATH": f"{tools}:{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "CURL_LOG": str(log),
        "SLM_NODE_ID": node_id,
        "SLM_AGENT_ENV_FILE": str(tmp_path / "environment"),
        "SLM_AGENT_CONFIG": str(tmp_path / "config.yaml"),
        "SLM_AGENT_SECRETS_FILE": str(tmp_path / "agent-secrets.env"),
        # Without these two a run on an enrolled node would reach its agent and overwrite its version file.
        "SLM_AGENT_NOTIFY_SOCKET": str(tmp_path / "notify.sock"),
        "SLM_AGENT_VERSION_FILE": str(tmp_path / "version.json"),
    }
    identity = ("-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null")
    subprocess.run([git, "init", "-q"], cwd=repo, env=env, check=True, timeout=30)
    commit = [git, *identity, "commit", "-q", "--allow-empty", "-m", 'say "hi" \\ there']
    subprocess.run(commit, cwd=repo, env=env, check=True, timeout=30)
    done = subprocess.run([bash, str(_HOOK)], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    return done, log.read_text(encoding="utf-8")


@pytest.mark.parametrize("node_id", ["node-1", ""], ids=["node-id-exported", "nothing-at-all"])
def test_without_configuration_the_hook_fails_and_sends_nothing(tmp_path: Path, node_id: str) -> None:
    done, sent = _run_hook(tmp_path, {}, node_id)
    assert done.returncode == 1
    assert "no SLM address configured" in done.stderr
    assert sent == ""


@pytest.mark.parametrize(
    ("config", "address"),
    [
        ({"environment": "SLM_NOTIFY_PORT=1\nSLM_ADMIN_URL=https://slm.invalid/env\n"}, "https://slm.invalid/env"),
        ({"config.yaml": '---\nnode_id: "n"\nadmin_url: "https://slm.invalid/slm"\n'}, "https://slm.invalid/slm"),
    ],
    ids=["environment-file", "agent-config"],
)
def test_the_hook_notifies_the_configured_server(tmp_path: Path, config: dict[str, str], address: str) -> None:
    done, sent = _run_hook(tmp_path, config | _SECRETS)
    assert done.returncode == 0, done.stderr
    assert f"{address}/api/code-sync/notify" in sent.splitlines()
    assert (tmp_path / "curl.log.headers").read_text(encoding="utf-8") == f"X-Internal-API-Key: {_KEY}\n"
    assert _KEY not in sent, "the key would show in the process list"
    payload = json.loads(sent[sent.rindex("\n{") : sent.rindex("}") + 1])
    assert payload["message"] == 'say "hi" \\ there', "a quote in the subject must not break the JSON"


@pytest.mark.parametrize(
    ("address", "secrets", "message"),
    [
        ("https://slm.invalid", {}, "no AUTOBOT_INTERNAL_API_KEY readable"),
        ("http://slm.invalid", _SECRETS, "is not https"),
        ("http://localhost.invalid", _SECRETS, "is not https"),
    ],
    ids=["no-key", "plain-http", "looks-local"],
)
def test_the_hook_does_not_send_a_call_the_server_refuses_or_a_key_in_the_clear(
    tmp_path: Path, address: str, secrets: dict[str, str], message: str
) -> None:
    done, sent = _run_hook(tmp_path, {"environment": f"SLM_ADMIN_URL={address}\n"} | secrets)
    assert done.returncode == 1
    assert message in done.stderr
    assert "code-sync/notify" not in sent


def test_plain_http_is_enough_on_the_node_itself(tmp_path: Path) -> None:
    done, sent = _run_hook(tmp_path, {"environment": "SLM_ADMIN_URL=http://localhost/slm\n"} | _SECRETS)
    assert done.returncode == 0, done.stderr
    assert "http://localhost/slm/api/code-sync/notify" in sent.splitlines()


def test_a_run_writes_only_the_version_file_it_is_given(tmp_path: Path) -> None:
    """Every path the hook writes or connects to can be set, so a test never touches the node's own files."""
    done, _ = _run_hook(tmp_path, {})
    head = json.loads((tmp_path / "version.json").read_text(encoding="utf-8"))["commit"]
    assert re.fullmatch(r"[0-9a-f]{40}", head), done.stdout
    text = _HOOK.read_text(encoding="utf-8")
    fixed = [line for line in text.splitlines() if "/var/" in line and not re.search(r"\$\{SLM_AGENT_\w+:-/var/", line)]
    assert fixed == []
