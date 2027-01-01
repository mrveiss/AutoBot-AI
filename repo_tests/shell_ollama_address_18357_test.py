# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shell scripts ask the one home which Ollama the backend dials (#18357).

``autobot_ollama_url`` (lib/ssot-config.sh) runs here against a stand-in project folder, as does
config/load_config.sh, and the three distributed scripts run whole with every network and process command stubbed.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SHARED = _ROOT / "autobot-infrastructure" / "shared" / "scripts"
_LIB = _SHARED / "lib" / "ssot-config.sh"
_SCRIPTS = ("check-health.sh", "distributed-status.sh", "start-coordinator.sh")
# Each records its arguments; pgrep finds nothing, so nothing is ever stopped.
_STUBS = {"curl": 0, "nc": 0, "python": 0, "ollama": 0, "pgrep": 1, "pkill": 0, "sleep": 0}


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(name="tree")
def _tree(tmp_path: Path) -> Path:
    """A project folder with the shared code, its own interpreter, and stubbed commands."""
    project, stubs = tmp_path / "project", tmp_path / "stubs"
    for folder in (project / "venv" / "bin", project / "autobot-backend", stubs):
        folder.mkdir(parents=True)
    # A copy, and its own checkout marker: through a link the code would find the real checkout's .env.
    (project / ".git").touch()
    shutil.copytree(
        _ROOT / "autobot_shared", project / "autobot_shared", ignore=shutil.ignore_patterns("__pycache__", "*_test.py")
    )
    _executable(project / "venv" / "bin" / "python", f'exec "{sys.executable}" "$@"')
    for name, code in _STUBS.items():
        _executable(stubs / name, f'echo "{name} $*" >> "{tmp_path}/calls"\nexit {code}')
    _executable(stubs / "ollama", f'echo "ollama $* OLLAMA_HOST=$OLLAMA_HOST" >> "{tmp_path}/calls"')
    # HTTP_ERROR: a server that answers with an error, which curl reports only when told to fail (-f).
    ollama_rc = 'case "$*" in */api/tags) [ -z "${HTTP_ERROR:-}" ] || case " $* " in *" -gsf "*) exit 22 ;; esac'
    ollama_rc += '\nexit "${OLLAMA_RC:-0}" ;; esac'
    _executable(stubs / "curl", f'echo "curl $*" >> "{tmp_path}/calls"\n{ollama_rc}\nexit 0')
    return tmp_path


def _run(tree: Path, *command: str, **ambient: str) -> subprocess.CompletedProcess[str]:
    project = str(tree / "project")
    env = {"PATH": f"{tree}/stubs:/usr/bin:/bin", "HOME": "/home/user"}
    env |= {"PROJECT_ROOT": project, "AUTOBOT_PROJECT_ROOT": project, **ambient}
    return subprocess.run(["bash", *command], capture_output=True, text=True, env=env, cwd=project, timeout=120)


def _ask(tree: Path, env_text: str | None, **ambient: str) -> tuple[int, str]:
    if env_text is not None:
        (tree / "project" / ".env").write_text(env_text, encoding="utf-8")
    done = _run(tree, "-c", f"set -euo pipefail; source '{_LIB}'; autobot_ollama_url", **ambient)
    return done.returncode, done.stdout.strip()


@pytest.mark.parametrize(
    "env_text, url",
    [
        (
            "AUTOBOT_OLLAMA_ENDPOINT=https://gateway/ollama\nAUTOBOT_OLLAMA_HOST=llm-node\n",
            "https://gateway:443/ollama",
        ),
        ("AUTOBOT_OLLAMA_URL=http://llm-node:9/api\n", "http://llm-node:9"),
        ("AUTOBOT_OLLAMA_HOST=llm-node\n", "http://llm-node:11434"),
        ("OLLAMA_HOST=llm-node:9\n", "http://llm-node:9"),
        ("", "http://127.0.0.1:11434"),
        (None, "http://127.0.0.1:11434"),
    ],
)
def test_the_shell_answer_follows_the_env_file(tree, env_text, url):
    assert _ask(tree, env_text) == (0, url)


def test_a_variable_the_caller_set_outranks_the_env_file(tree):
    answer = _ask(tree, "AUTOBOT_OLLAMA_HOST=llm-node\n", AUTOBOT_OLLAMA_HOST="other-node")

    assert answer == (0, "http://other-node:11434")


def test_a_default_a_parent_script_holds_is_not_a_choice_in_its_child(tree):
    (tree / "project" / ".env").write_text("OLLAMA_HOST=llm-node:9\n", encoding="utf-8")
    child = f"printenv AUTOBOT_OLLAMA_HOST AUTOBOT_OLLAMA_PORT; source '{_LIB}'; autobot_ollama_url"

    assert _run(tree, "-c", f"source '{_LIB}'; bash -c \"{child}\"").stdout.split() == ["http://llm-node:9"]


@pytest.mark.parametrize("env_text", ["AUTOBOT_OLLAMA_HOST=llm-node\n", ""])
def test_a_child_gets_the_host_only_when_something_set_it(tree, env_text):
    (tree / "project" / ".env").write_text(env_text, encoding="utf-8")
    (tree / "project" / "blank").write_text("AUTOBOT_OLLAMA_HOST=\n", encoding="utf-8")
    script = f"source '{_LIB}'; ssot_load_env_files '{tree}/project/blank'; printenv AUTOBOT_OLLAMA_HOST"

    assert _run(tree, "-c", script).stdout.split() == (["llm-node"] if env_text else [])


@pytest.mark.parametrize("value", ["llm-node", "a'b", "a\\b", "a b", "a&b"])
def test_a_callers_value_reaches_the_env_reader_unchanged(tree, value):
    from autobot_shared.ssot_ollama_env_file import values_of

    done = _run(tree, "-c", f"source '{_LIB}'; printf '%s' \"$_AUTOBOT_OLLAMA_CALLER\"", OLLAMA_URL=value)

    assert values_of(done.stdout) == {"OLLAMA_URL": value}


def test_credentials_are_not_printed(tree):
    address = "https://user:hunter2@llm-node"  # pragma: allowlist secret
    done = _run(tree, "-c", f"source '{_LIB}'; autobot_ollama_url", AUTOBOT_OLLAMA_URL=address)

    assert done.stdout.strip() == "https://llm-node:443"
    assert "hunter2" not in done.stdout + done.stderr


def test_a_checkout_without_its_own_venv_asks_the_one_resolver(tree):
    project = tree / "project"
    (project / "venv" / "bin" / "python").unlink()
    (project / "scripts" / "lib").mkdir(parents=True)
    for name in ("scripts/lib/hook-python.sh", ".python-version"):
        shutil.copy(_ROOT / name, project / name)
    (tree / "active" / "bin").mkdir(parents=True)
    _executable(tree / "active" / "bin" / "python", f'exec "{sys.executable}" "$@"')

    answer = _ask(tree, "AUTOBOT_OLLAMA_HOST=llm-node\n", VIRTUAL_ENV=str(tree / "active"))

    assert answer == (0, "http://llm-node:11434")


def test_no_interpreter_that_can_answer_is_no_output(tree):
    _executable(tree / "project" / "venv" / "bin" / "python", "exit 1")

    code, out = _ask(tree, "AUTOBOT_OLLAMA_HOST=llm-node\n")

    assert code != 0 and out == ""


def _calls(tree: Path) -> str:
    return (tree / "calls").read_text(encoding="utf-8")


def _records(tree: Path, call: str, seconds: float = 10) -> bool:
    """Whether *call* is recorded; waits, since a background process may write after the script has ended."""
    deadline = time.monotonic() + seconds
    while call not in _calls(tree):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@pytest.mark.parametrize("script", _SCRIPTS)
def test_each_script_shows_and_checks_the_dialled_address(tree, script):
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_ENDPOINT=https://gateway/ollama\n", encoding="utf-8")

    done = _run(tree, str(_SHARED / "distributed" / script))

    assert "https://gateway:443/ollama" in done.stdout, done.stderr
    assert "127.0.0.1:11434" not in done.stdout
    assert "https://gateway:443/ollama/api/tags" in _calls(tree)


@pytest.mark.parametrize("script", _SCRIPTS)
def test_each_script_says_unknown_and_does_not_guess(tree, script):
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_HOST=${NODE}\n", encoding="utf-8")

    done = _run(tree, str(_SHARED / "distributed" / script))

    assert "unknown" in done.stdout.lower(), done.stderr
    assert "api/tags" not in _calls(tree)
    assert not _records(tree, "ollama serve", seconds=1)  # a background start would be recorded late


@pytest.mark.parametrize(
    "url, rc, starts",
    [
        ("http://127.0.0.1:11434", "7", True),
        ("http://[::1]:9", "7", True),
        ("http://llm-node:9", "7", False),
        ("http://127.a.example.test:9", "7", False),  # a host name, not this machine
        ("https://localhost/ollama", "60", False),  # a certificate curl rejects: something is running
    ],
)
def test_a_local_server_is_started_only_where_nothing_listens_here(tree, url, rc, starts):
    (tree / "project" / ".env").write_text(f"AUTOBOT_OLLAMA_ENDPOINT={url}\n", encoding="utf-8")
    script = str(_SHARED / "distributed" / "start-coordinator.sh")

    done = _run(tree, script, OLLAMA_RC=rc, AUTOBOT_OLLAMA_PORT="11434")

    if starts:
        assert _records(tree, f"ollama serve OLLAMA_HOST={url.removeprefix('http://')}\n"), done.stdout
    else:
        assert not _records(tree, "ollama serve", seconds=1), done.stdout
    assert ("did not answer" in done.stdout) is not starts


def test_an_overlay_loaded_later_is_part_of_the_answer(tree):
    (tree / "project" / "overlay").write_text("AUTOBOT_OLLAMA_HOST=overlay-node\n", encoding="utf-8")
    script = f"source '{_LIB}'; ssot_load_env_files '{tree}/project/overlay'; autobot_ollama_url"

    assert _run(tree, "-c", script).stdout.strip() == "http://overlay-node:11434"


def test_the_config_loader_exports_no_default_and_keeps_a_given_value(tree):
    (tree / "project" / ".env").write_text("OLLAMA_PORT=9\n", encoding="utf-8")
    loader = _SHARED.parent / "config" / "load_config.sh"

    done = _run(tree, "-c", f"source '{loader}'; printenv OLLAMA_HOST OLLAMA_PORT OLLAMA_URL; echo \"$OLLAMA_HOST\"")

    assert done.stdout.split() == ["9", "127.0.0.1"], done.stderr


def test_the_config_loader_hands_out_the_same_address(tree):
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_ENDPOINT=https://gateway/ollama\n", encoding="utf-8")
    loader = _SHARED.parent / "config" / "load_config.sh"

    done = _run(tree, "-c", f"source '{loader}'; echo \"$OLLAMA_URL\"; get_service_url ollama")

    assert done.stdout.split() == ["https://gateway:443/ollama"] * 2, done.stderr


def test_the_library_names_every_input_the_one_home_reads():
    from autobot_shared.ssot_ollama_host import OllamaAddressSettings

    names = {field.alias for field in OllamaAddressSettings.model_fields.values()}
    names |= {f"AUTOBOT_OLLAMA_{part}" for part in ("ENDPOINT", "HOST", "PORT")}
    listed = next(
        line
        for line in _LIB.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("for _ssot_name in AUTOBOT")
    )

    assert names == set(listed.split(" in ")[1].split(";")[0].split())


@pytest.mark.parametrize(
    "script, verdict",
    [("check-health.sh", "Checking Ollama... Failed"), ("start-coordinator.sh", "Server answered with an error")],
)
def test_a_server_that_answers_with_an_error_is_not_healthy(tree, script, verdict):
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_HOST=llm-node\n", encoding="utf-8")

    done = _run(tree, str(_SHARED / "distributed" / script), HTTP_ERROR="1")

    assert verdict in done.stdout, done.stdout + done.stderr
    if script == "start-coordinator.sh":  # it says which address it asked (#23916)
        assert "config.yaml is not read" in done.stdout


def test_the_process_a_script_starts_gets_the_address_that_was_checked(tree):
    """#23916: ``.env`` overwrote what the caller exported, so the check and the backend read two hosts."""
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_HOST=llm-node\n", encoding="utf-8")
    script = f"source '{_LIB}'; autobot_ollama_url; printenv AUTOBOT_OLLAMA_HOST"

    done = _run(tree, "-c", script, AUTOBOT_OLLAMA_HOST="other-node")

    assert done.stdout.split() == ["http://other-node:11434", "other-node"], done.stderr


def test_the_config_loader_s_variable_is_the_dialled_address(tree):
    """#23916: a caller's ``OLLAMA_URL`` ranks below ``AUTOBOT_OLLAMA_HOST`` in the backend."""
    (tree / "project" / ".env").write_text("AUTOBOT_OLLAMA_HOST=llm-node\n", encoding="utf-8")
    loader = _SHARED.parent / "config" / "load_config.sh"
    script = f"source '{loader}'; printenv OLLAMA_URL; get_service_url ollama"

    done = _run(tree, "-c", script, OLLAMA_URL="http://old-node:9")

    assert done.stdout.split() == ["http://llm-node:11434"] * 2, done.stderr
