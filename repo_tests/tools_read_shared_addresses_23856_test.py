# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The infrastructure tools read the backend's and the log viewer's address from the shared settings (#23856).

Each stated its own, so on an install with another host or port it talked to the wrong place.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import pytest
from repo_tests._paths import repo_root

from autobot_shared.env_registry import REGISTRY
from autobot_shared.ssot_config import PortConfig
from autobot_shared.ssot_log_viewer import LogViewerSettings, log_viewer_url_for_credentials
from autobot_shared.testkit.module_loader import load_module_from_path
from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()
_SCRIPTS = _ROOT / "autobot-infrastructure" / "shared" / "scripts"
_VIEWER = "AUTOBOT_LOG_VIEWER_URL"
_SEQ_TOOLS = ("setup/analytics/seq_auth_setup.py", "setup/analytics/setup_seq_analytics.py")
#: Writes a deployment's ``.env``, so it states ports by design.
_ENV_WRITER = "autobot-infrastructure/shared/scripts/generate-env-files.py"


def _sources() -> list[str]:
    folder = _SCRIPTS.relative_to(_ROOT).as_posix()
    return tracked_paths(_ROOT, f"{folder}/*.py", f"{folder}/*.sh")


def _stating(root: Path, files: list[str], port: int) -> set[str]:
    number = re.compile(rf"(?<!\d){port}(?!\d)")
    return {name for name in files if number.search((root / name).read_text(encoding="utf-8", errors="replace"))}


def test_no_script_states_the_log_viewers_port() -> None:
    files = _sources()
    assert len(files) >= 200, "the scan did not reach the script tree"
    assert _stating(_ROOT, files, urlsplit(REGISTRY[_VIEWER].default).port) == {_ENV_WRITER}


def test_a_stated_port_is_seen(tmp_path: Path) -> None:
    tool = tmp_path / _SCRIPTS.relative_to(_ROOT) / "x.py"
    tool.parent.mkdir(parents=True)
    tool.write_text('URL = "http://seq.invalid:5341"\nOTHER = 15341\n', encoding="utf-8")
    files = [tool.relative_to(tmp_path).as_posix()]
    assert _stating(tmp_path, files, 5341) == set(files)
    assert _stating(tmp_path, files, 534) == set()


_ADDRESS = re.compile(r"https?://[\w.]|\b\d{1,3}(?:\.\d{1,3}){3}\b|localhost")


def _stated_addresses(text: str) -> list[str]:
    """Hosts, URLs and the backend's port in ``text``."""
    port = str(PortConfig.model_fields["backend"].default)
    return [*_ADDRESS.findall(text), *re.findall(rf"\b{port}\b", text)]


@pytest.mark.parametrize(("name", "own"), [("port_forwarder.py", ["127.0.0.3"]), ("test_chat_debug.py", [])])
def test_the_backend_tools_do_not_state_the_backends_address(name: str, own: list[str]) -> None:
    """The forwarder keeps the loopback address it listens on, which is not the backend's."""
    text = (_SCRIPTS / "analysis" / name).read_text(encoding="utf-8")
    assert _stated_addresses(text) == own
    assert "config.backend_url" in text


@pytest.mark.parametrize("line", ['"http://backend.invalid"', '"10.0.0.1"', "port=8001", "localhost"])
def test_a_stated_backend_address_is_seen(line: str) -> None:
    assert _stated_addresses(line)


def test_the_projects_env_file_sets_the_log_viewers_address(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A tool run by hand has no ``.env`` in its environment."""
    monkeypatch.delenv(_VIEWER, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(f"{_VIEWER}=http://viewer.invalid:1234\n", encoding="utf-8")
    assert LogViewerSettings(_env_file=env_file).url == "http://viewer.invalid:1234"
    monkeypatch.setenv(_VIEWER, "http://environment.invalid")
    assert LogViewerSettings(_env_file=env_file).url == "http://environment.invalid"
    monkeypatch.setenv(_VIEWER, "")
    assert LogViewerSettings(_env_file=None).url == REGISTRY[_VIEWER].default


def _forwarder(monkeypatch: pytest.MonkeyPatch, backend_url: str):
    module = load_module_from_path("port_forwarder_23856", _SCRIPTS / "analysis/port_forwarder.py", register=False)
    for name in ("LISTEN_HOST", "LISTEN_PORT", "TARGET_HOST", "TARGET_PORT"):
        monkeypatch.delenv(f"FORWARD_{name}", raising=False)
    monkeypatch.setattr(module, "config", SimpleNamespace(backend_url=backend_url))
    return module


def test_the_forwarder_targets_the_configured_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _forwarder(monkeypatch, "https://backend.invalid:9443")
    assert module.endpoints()[1:] == (9443, "backend.invalid", 9443)


def test_the_forward_variables_win(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _forwarder(monkeypatch, "http://backend.invalid:9001")
    given = {"LISTEN_HOST": "listen.invalid", "LISTEN_PORT": "7001", "TARGET_HOST": "t.invalid", "TARGET_PORT": "7002"}
    for name, value in given.items():
        monkeypatch.setenv(f"FORWARD_{name}", value)
    assert module.endpoints() == ("listen.invalid", 7001, "t.invalid", 7002)


def test_seq_analytics_uses_the_setting_unless_told_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_module_from_path("setup_seq_analytics_23856", _SCRIPTS / _SEQ_TOOLS[1], register=False)
    monkeypatch.setenv(_VIEWER, "https://viewer.invalid:1234/")
    assert module.SeqAnalyticsSetup().seq_url == "https://viewer.invalid:1234"
    assert module.SeqAnalyticsSetup("https://given.invalid").seq_url == "https://given.invalid"
    assert module.SeqAnalyticsSetup().config_file.is_file(), "the queries it creates are in shared/config"


@pytest.mark.parametrize("url", ["https://viewer.invalid", "http://localhost:1234", "http://[::1]:1234"])
def test_credentials_go_to_https_or_to_this_machine(url: str) -> None:
    assert log_viewer_url_for_credentials(f"{url}/") == url


@pytest.mark.parametrize("given", [None, "http://viewer.invalid:1234"])
def test_no_seq_tool_sends_credentials_over_plain_http(monkeypatch: pytest.MonkeyPatch, given: str | None) -> None:
    """The address may come from the setting or from ``--seq-url``."""
    monkeypatch.setenv(_VIEWER, "http://viewer.invalid:1234")
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    auth, analytics = (
        load_module_from_path(f"seq_{i}_23856", _SCRIPTS / n, register=False) for i, n in enumerate(_SEQ_TOOLS)
    )
    forwarder = load_module_from_path("seq_forwarder_23856", _SCRIPTS / "seq_log_forwarder.py", register=False)
    with pytest.raises(ValueError, match="No credentials"):
        analytics.SeqAnalyticsSetup(given, password="p")  # noqa: S106
    with pytest.raises(ValueError, match="No credentials"):
        forwarder.SeqLogForwarder(given, "key")
    assert forwarder.SeqLogForwarder(given).seq_url == "http://viewer.invalid:1234", "without a key nothing is secret"
    session = MagicMock()
    monkeypatch.setattr(auth.requests, "Session", session)
    assert auth.create_seq_api_key(given, "u", "p") is None
    session.assert_not_called()


def test_an_ipv6_backend_keeps_its_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    module = load_module_from_path("validate_23856", _SCRIPTS / "validate-native-deployment.py", register=False)
    check = module._web_check("Backend", "http://[::1]:9001", "/health")
    assert (check.host, check.port) == ("[::1]", 9001)
    assert module._web_check("Backend", "https://backend.invalid", "/").host == "backend.invalid"


@pytest.mark.parametrize(
    "name",
    [
        "monitoring_system.py",
        "validate-native-deployment.py",
        "utilities/system_monitor.py",
        "analysis/test_chat_debug.py",
    ],
)
def test_a_tool_that_asks_an_https_service_trusts_the_deployments_ca(name: str) -> None:
    """``.env`` can name the CA, and only the settings read that file."""
    text = (_SCRIPTS / name).read_text(encoding="utf-8")
    calls = re.findall(r"get_internal_tls_context\([^()]+\)", text)
    assert calls and all(call.endswith("config.misc.tls_ca_path)") for call in calls)


def test_the_full_seq_setup_passes_its_options_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """``--seq-url`` and ``--username`` were accepted and then ignored."""
    module = load_module_from_path("seq_auth_setup_23856", _SCRIPTS / _SEQ_TOOLS[0], register=False)
    calls = []
    monkeypatch.setattr(module, "create_seq_api_key", lambda *args: calls.append(args) or "key")
    monkeypatch.setattr(module, "setup_basic_seq_queries", lambda *args: calls.append(args))
    monkeypatch.setattr(module, "verify_seq_logs", lambda *args: calls.append(args) or True)
    monkeypatch.setenv(_VIEWER, "http://viewer.invalid")
    module.main("http://given.invalid", "operator")
    assert calls == [("http://given.invalid", "operator"), ("http://given.invalid", "key"), ("http://given.invalid",)]
    calls.clear()
    module.main()
    assert calls[0] == ("http://viewer.invalid", None)


@pytest.mark.parametrize(
    ("listen", "target", "loops"),
    [
        (("127.0.0.3", 7001), ("127.0.0.3", 7001), True),
        (("0.0.0.0", 7001), ("127.0.0.1", 7001), True),  # noqa: S104 - compared, never bound
        (("127.0.0.3", 7001), ("127.0.0.1", 7001), False),
        (("127.0.0.3", 7001), ("127.0.0.3", 7002), False),
        (("0.0.0.0", 7001), ("192.0.2.1", 7001), False),  # noqa: S104 - a documentation address, never this machine's
    ],
)
def test_the_forwarder_refuses_its_own_listener_as_target(monkeypatch, listen, target, loops: bool) -> None:
    module = _forwarder(monkeypatch, "http://backend.invalid:9001")
    assert module.reaches_itself(*listen, *target) is loops
    if loops:
        with pytest.raises(SystemExit, match="to itself"):
            module.start_forwarder(*listen, *target)


def test_a_failed_login_to_a_remote_seq_offers_no_local_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reset runs in a container on this machine, so it would change another Seq than the one named."""
    module = load_module_from_path("seq_auth_setup_23856", _SCRIPTS / _SEQ_TOOLS[0], register=False)
    asked, searched = [], []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "n")
    monkeypatch.setattr(module, "_find_seq_container", lambda: searched.append(1) or "")
    monkeypatch.setattr(module, "create_seq_api_key", lambda *_args: None)
    monkeypatch.setattr(module, "setup_basic_seq_queries", lambda *_args: None)
    monkeypatch.setattr(module, "verify_seq_logs", lambda *_args: False)
    module.main("http://viewer.invalid:1234")
    assert module.reset_seq_admin_password("http://viewer.invalid:1234") is False
    assert (asked, searched) == ([], [])
    module.main("http://localhost:1234")
    assert len(asked) == 1
    assert module.reset_seq_admin_password("http://localhost:1234") is False
    assert searched == [1], "a Seq on this machine is still looked for"


@pytest.mark.parametrize(
    ("slm_url", "expected"),
    [
        ("", "https://slm.invalid/grafana"),
        ("https://edge.invalid:9443", "https://edge.invalid:9443/grafana"),
        ("https://edge.invalid:9443/slm/", "https://edge.invalid:9443/grafana"),
    ],
)
def test_the_grafana_links_name_the_slms_web_server(slm_url: str, expected: str) -> None:
    module = load_module_from_path("grafana_23856", _SCRIPTS / "test_grafana_integration.py", register=False)
    config = SimpleNamespace(misc=SimpleNamespace(slm_url=slm_url), vm=SimpleNamespace(slm="slm.invalid"))
    assert module.grafana_url(config) == expected


def test_the_seq_wrapper_does_not_load_the_env_file_over_the_environment() -> None:
    """``ssot-config.sh`` lets ``.env`` win; the forwarder itself lets the environment win."""
    lines = (_SCRIPTS / "utilities/start-seq-forwarder.sh").read_text(encoding="utf-8").splitlines()
    assert not [line for line in lines if line.lstrip().startswith(("source ", ". "))]


def test_the_frontend_analysis_checks_certificates_and_trusts_the_deployments_ca(monkeypatch, tmp_path: Path) -> None:
    library = (_SCRIPTS / "debug/frontend_analysis_lib.py").read_text(encoding="utf-8")
    assert "ignore_https_errors" not in library
    assert "env=browser_environment(home, deployment_ca())" in library
    module = load_module_from_path("browser_trust_23856", _SCRIPTS / "debug/browser_trust.py", register=True)
    ca, home, runs = tmp_path / "ca.pem", tmp_path / "home", []
    ca.touch()
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **_kw: runs.append(argv))
    monkeypatch.setattr(module.shutil, "which", lambda name: f"/bin/{name}")
    before = module.os.environ.get("HOME")
    assert module.browser_environment(str(home), None).get("HOME") == before and not runs
    assert module.browser_environment(str(home), ca)["HOME"] == str(home)
    database = f"sql:{home / '.pki' / 'nssdb'}"
    assert [argv[:4] for argv in runs] == [["/bin/certutil", "-d", database, flag] for flag in ("-N", "-A")]
    assert runs[1][-3:] == ["C,,", "-i", str(ca)]
    monkeypatch.setattr(module.shutil, "which", lambda _name: None)
    assert module.browser_environment(str(home), ca).get("HOME") == before


def _monitor(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    module = load_module_from_path("monitoring_system_23856", _SCRIPTS / "monitoring_system.py", register=False)
    return module, module.SystemMonitor.__new__(module.SystemMonitor)


@pytest.mark.parametrize(("error", "status"), [("ClientConnectorSSLError", "error"), ("ClientConnectorError", "down")])
def test_a_refused_certificate_is_not_a_service_that_is_down(monkeypatch, error: str, status: str) -> None:
    module, monitor = _monitor(monkeypatch)
    failure = getattr(module.aiohttp, error)(MagicMock(), OSError("refused"))
    monkeypatch.setattr(module, "_tls_for", MagicMock(side_effect=failure))
    metrics: dict = {}
    asyncio.run(monitor._check_http_service_health("https://frontend.invalid", "frontend", metrics))
    assert metrics["status"] == status


def test_the_monitor_asks_redis_itself_not_a_local_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a listener on this machine a healthy Redis on another one was reported as down."""
    module, monitor = _monitor(monkeypatch)
    stored: list = []
    monkeypatch.setattr(module.psutil, "net_connections", lambda **_kw: [])
    monkeypatch.setattr(module, "get_async_redis_client", AsyncMock(return_value=AsyncMock()))
    monitor._get_process_metrics = lambda _name: {}
    monitor._store_application_metrics = lambda name, metrics: stored.append((name, metrics["status"]))
    asyncio.run(monitor._collect_service_metrics({"name": "redis", "url": None}))
    assert stored == [("redis", "healthy")]
