# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No infrastructure script states a private host address where the deployment's own belongs (#23865).

Invented addresses stood in for the real ones, so the tools checked, printed or handed out a host that no
install has.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from repo_tests._paths import repo_root

from autobot_shared.redis_management.endpoint import RedisEndpoint, resolve_redis_endpoint
from autobot_shared.testkit.module_loader import load_module_from_path
from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()
_SCRIPTS = "autobot-infrastructure/shared/scripts"
_PRIVATE = re.compile(
    r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.]*\d)",
)
#: Scripts whose private address is not a host of the deployment, or is removed elsewhere. Only shrinks.
_ALLOWED = {
    "analysis/demo_secure_web_research.py": "an address the web research guard must refuse",
    "analysis/test_web_research_security.py": "an address the web research guard must refuse",
    "utilities/test-authentication-security.py": "a made-up client address given to the check",
    "logging/log_forwarder.py": "the example in an option's help text",
    "generate-env-files.py": "the container network, written to a deployment's .env",
    "hooks/pre-commit-hardcoded-values_test.py": "input for the hardcoded value hook",
}


def _scripts() -> list[str]:
    return tracked_paths(_ROOT, f"{_SCRIPTS}/*.py", f"{_SCRIPTS}/*.sh")


def _stating(root: Path, files: list[str]) -> set[str]:
    return {
        name.removeprefix(f"{_SCRIPTS}/")
        for name in files
        if _PRIVATE.search((root / name).read_text(encoding="utf-8", errors="replace"))
    }


def test_no_script_states_a_private_host_address() -> None:
    files = _scripts()
    assert len(files) >= 200, "the scan did not reach the script tree"
    new = sorted(_stating(_ROOT, files) - set(_ALLOWED))
    assert not new, f"read the host from autobot_shared.ssot_config instead: {new}"


def test_every_listed_script_still_states_one() -> None:
    stale = sorted(set(_ALLOWED) - _stating(_ROOT, _scripts()))
    assert not stale, f"no private address left; delete from _ALLOWED: {stale}"


@pytest.mark.parametrize("address", ["10.0.0.4", "192.168.1.5", "172.16.0.2", "172.31.0.2"])
def test_a_stated_private_address_is_seen(tmp_path: Path, address: str) -> None:
    tool = tmp_path / _SCRIPTS / "debug" / "x.py"
    tool.parent.mkdir(parents=True)
    tool.write_text(f'URL = "http://{address}:1234"\n', encoding="utf-8")
    assert _stating(tmp_path, [f"{_SCRIPTS}/debug/x.py"]) == {"debug/x.py"}


@pytest.mark.parametrize("text", ["127.0.0.1", "172.32.0.1", "8.10.0.0.4", "version 10.0.4"])
def test_other_numbers_are_not_private_addresses(text: str) -> None:
    assert not _PRIVATE.search(text)


def test_the_deployment_check_uses_the_configured_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(_ROOT / _SCRIPTS))  # as when the script is run
    module = load_module_from_path(
        "validate_native_deployment_23865", _ROOT / _SCRIPTS / "validate-native-deployment.py", register=True
    )
    names = ("main", "npu", "redis", "aistack", "ollama", "browser")
    monkeypatch.setattr(
        module,
        "config",
        SimpleNamespace(
            backend_url="https://backend.invalid:9443",
            ollama_url="https://gateway.invalid/llm",
            vm=SimpleNamespace(**{name: f"{name}.invalid" for name in names}),
            port=SimpleNamespace(vnc=1, npu=2, redis=3, aistack=4, ollama=5, browser=6),
        ),
    )
    monkeypatch.setattr(module, "try_frontend_url", lambda _config: "https://frontend.invalid")
    checks = {c.name: (c.scheme, c.host, c.port) for c in module._build_service_definitions()}
    assert checks["Backend"] == ("https", "backend.invalid", 9443)
    assert checks["Frontend"] == ("https", "frontend.invalid", 443)
    assert checks["Redis Stack"] == ("http", "redis.invalid", 3)
    assert checks["Ollama"] == ("https", "gateway.invalid", 443), "the address clients dial (#18357)"
    assert all(host.endswith(".invalid") for _scheme, host, _port in checks.values())
    monkeypatch.setattr(module, "try_frontend_url", lambda _config: None)
    assert "Frontend" not in {c.name for c in module._build_service_definitions()}


@pytest.mark.parametrize("tls", [False, True])
def test_an_exported_redis_endpoint_is_read_back_unchanged(monkeypatch: pytest.MonkeyPatch, tls: bool) -> None:
    exported = RedisEndpoint(host="redis.invalid", port=7001, tls=tls)
    monkeypatch.setenv("AUTOBOT_REDIS_TLS_ENABLED", str(not tls).lower())  # the reader starts from the opposite
    for name, value in exported.env_settings().items():
        monkeypatch.setenv(name, value)
    read = resolve_redis_endpoint()
    assert (read.host, read.port, read.tls) == (exported.host, exported.port, exported.tls)


def test_the_key_export_writes_the_resolved_endpoint() -> None:
    source = (_ROOT / _SCRIPTS / "export_service_keys.py").read_text(encoding="utf-8")
    assert "endpoint = resolve_redis_endpoint()" in source
    assert "endpoint.env_settings()" in source
    assert not re.search(r"REDIS_(?:HOST|PORT)=", source)
