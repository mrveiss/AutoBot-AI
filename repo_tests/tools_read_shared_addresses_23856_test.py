# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The infrastructure tools read the backend's and the log viewer's address from the shared settings (#23856).

Each stated its own, so on an install with another host or port it talked to the wrong place.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from repo_tests._paths import repo_root

from autobot_shared.env_registry import REGISTRY
from autobot_shared.ssot_config import PortConfig
from autobot_shared.ssot_log_viewer import LogViewerSettings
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
    monkeypatch.setenv(_VIEWER, "http://viewer.invalid:1234/")
    assert module.SeqAnalyticsSetup().seq_url == "http://viewer.invalid:1234"
    assert module.SeqAnalyticsSetup("http://given.invalid").seq_url == "http://given.invalid"
    assert module.SeqAnalyticsSetup().config_file.is_file(), "the queries it creates are in shared/config"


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
