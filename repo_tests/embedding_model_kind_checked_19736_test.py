# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An update keeps a deployed embedding model only when it can embed (#19736).

#15502 keeps the deployed AUTOBOT_EMBEDDING_MODEL so an update never strands the index. That holds
for a model that embeds -- its vectors are the index. A model the model server reports cannot embed
(installs from before 2026-10-11 carry the light chat model there, #18834) never wrote a vector, so
keeping it only keeps the knowledge base broken. The read task asks the server named in the same env
file; "not-embedding" falls back to the canonical default, anything unanswerable keeps the value.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_READ = "autobot-slm-backend/ansible/_shared/tasks/read_deployed_embedding_model.yml"
_KIND = "_embedding_kind_probe"
_NOT = "'not-embedding'"


def _tasks() -> list[dict]:
    return yaml.safe_load((repo_root() / _READ).read_text(encoding="utf-8"))


def _kind_task() -> dict:
    return next(t for t in _tasks() if t.get("register") == _KIND)


def _fake_curl(bin_dir: Path, body: str, log: Path) -> None:
    """A curl on PATH that records its URL and prints *body* (empty body: the server is down)."""
    script = bin_dir / "curl"
    script.write_text(
        f'#!/bin/sh\nfor a in "$@"; do last="$a"; done\necho "$last" >> "{log}"\n'
        + (f"cat <<'JSON'\n{body}\nJSON\n" if body else "exit 7\n"),
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


def _script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run_cmd(
    tmp_path: Path,
    files: str,
    body: str,
    *,
    interpreter: bool = True,
    venv: str = "venv",
    run_as: str = "",
    broken_first: bool = False,
) -> tuple[str, str]:
    bin_dir, log = tmp_path / "bin", tmp_path / "curl.log"
    bin_dir.mkdir()
    _fake_curl(bin_dir, body, log)
    deployed = tmp_path / "deployed"
    deployed.mkdir()
    # A copy, and its own checkout marker: through a link the code would find the real checkout's .env.
    (deployed / ".git").touch()
    skipped = shutil.ignore_patterns("__pycache__", "*_test.py")
    shutil.copytree(repo_root() / "autobot_shared", deployed / "autobot_shared", ignore=skipped)
    if interpreter:
        _script(deployed / venv / "bin" / "python", f'exec "{sys.executable}" "$@"')
    if broken_first:  # the layout asked first
        _script(deployed / "autobot-backend" / "venv" / "bin" / "python", "exit 1")
    _script(bin_dir / "runuser", f'echo "$1 $2" >> "{tmp_path / "runuser.log"}"\nshift 3\nexec "$@"')
    cmd = _kind_task()["ansible.builtin.shell"]["cmd"].replace("{{ deployed_embedding_env_files | join(' ') }}", files)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MODEL": "phi3:mini",
        "SHARED_ROOT": str(deployed),
        "RUN_AS": run_as,
        "PROBE_TIMEOUT_S": "1",
    }
    out = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, check=True, env=env)
    return out.stdout.strip(), log.read_text(encoding="utf-8").strip() if log.exists() else ""


def _run_probe(tmp_path: Path, env_text: str, body: str, **options: bool | str) -> tuple[str, str]:
    env_file = tmp_path / "backend.env"
    env_file.write_text("AUTOBOT_EMBEDDING_MODEL=phi3:mini\n" + env_text, encoding="utf-8")
    return _run_cmd(tmp_path, str(env_file), body, **options)


@pytest.mark.parametrize(
    ("body", "verdict"),
    [
        ('{"capabilities": ["embedding"], "details": {}}', "embedding"),
        ('{"details": {},\n "capabilities": ["completion", "tools"]}', "not-embedding"),
        ('{"error": "model not found"}', "unknown"),
        ("", "unknown"),
    ],
)
def test_the_server_answer_maps_to_one_verdict(tmp_path: Path, body: str, verdict: str) -> None:
    assert _run_probe(tmp_path, "AUTOBOT_OLLAMA_HOST=llm-node\nAUTOBOT_OLLAMA_PORT=9\n", body)[0] == verdict


def test_the_probe_asks_the_server_the_env_file_names(tmp_path: Path) -> None:
    _, url = _run_probe(tmp_path, 'AUTOBOT_OLLAMA_HOST="llm-node"\r\nAUTOBOT_OLLAMA_PORT=9\n', "")
    assert url == "http://llm-node:9/api/show"


def test_an_export_line_is_no_address_for_the_service_manager(tmp_path: Path) -> None:
    """#23916: the service ignores the line, so the check must not ask the server it names."""
    env_text = "export AUTOBOT_OLLAMA_HOST=llm-node\n"
    assert _run_probe(tmp_path, env_text, '{"capabilities": ["completion"]}') == ("unknown", "")


def test_an_interpreter_that_cannot_answer_leaves_it_to_the_next(tmp_path: Path) -> None:
    """#23916: the check stopped at the first interpreter it found, and kept the model as "unknown"."""
    _, url = _run_probe(tmp_path, "AUTOBOT_OLLAMA_HOST=llm-node\n", "", broken_first=True)
    assert url == "http://llm-node:11434/api/show"


@pytest.mark.parametrize("env_text", ["AUTOBOT_OLLAMA_HOST=0.0.0.0\n", "OTHER=1\n"])
def test_a_wildcard_or_missing_host_is_the_backends_own_loopback(tmp_path: Path, env_text: str) -> None:
    _, url = _run_probe(tmp_path, env_text, "")
    assert url == "http://127.0.0.1:11434/api/show"


def test_the_server_asked_is_the_one_the_knowledge_base_embeds_on(tmp_path: Path) -> None:
    env_text = "AUTOBOT_OLLAMA_HOST=llm-node\nAUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT=http://vectors:7\n"

    assert _run_probe(tmp_path, env_text, "")[1] == "http://vectors:7/api/show"


@pytest.mark.parametrize("env_text", ["AUTOBOT_OLLAMA_HOST=llm-node\n", "AUTOBOT_OLLAMA_PORT=not-a-port\n"])
def test_no_answer_from_the_deployed_code_asks_no_server(tmp_path: Path, env_text: str) -> None:
    usable = "not-a-port" in env_text  # a broken file with an interpreter, or a good file without one
    verdict, url = _run_probe(tmp_path, env_text, '{"capabilities": ["completion"]}', interpreter=usable)
    assert (verdict, url) == ("unknown", "")


@pytest.mark.parametrize("venv", ["autobot-backend/venv", "venv"])
def test_both_install_layouts_are_asked_as_the_service_user(tmp_path: Path, venv: str) -> None:
    _, url = _run_probe(tmp_path, "AUTOBOT_OLLAMA_HOST=llm-node\n", "", venv=venv, run_as="svc")
    assert url == "http://llm-node:11434/api/show"
    assert (tmp_path / "runuser.log").read_text(encoding="utf-8").strip() == "-u svc"


def test_the_task_names_the_install_root_and_the_service_user() -> None:
    import jinja2

    given = {"autobot": {"base_dir": "/srv/app"}, "backend_user": "svc"}
    rendered = {k: jinja2.Template(v).render(given) for k, v in _kind_task()["environment"].items() if k != "MODEL"}
    assert (rendered["SHARED_ROOT"], rendered["RUN_AS"]) == ("/srv/app", "svc")


def test_the_probe_reads_no_address_variable_itself() -> None:
    assert "OLLAMA_" not in str(_kind_task())


def test_the_model_reaches_the_shell_through_the_environment_not_the_command() -> None:
    task = _kind_task()
    assert task["environment"]["MODEL"] == "{{ _embedding_model_probe.stdout | trim }}"
    assert "_embedding_model_probe" not in task["ansible.builtin.shell"]["cmd"]


def test_keep_is_refused_only_on_a_definite_not_embedding_verdict() -> None:
    keep = next(t for t in _tasks() if "ansible.builtin.set_fact" in t)
    assert any(_KIND in c and "!=" in c and _NOT in c for c in keep["when"])
    assert any("default('unknown')" in c for c in keep["when"] if _KIND in c)


def test_a_replacement_is_announced_on_every_run_it_happens() -> None:
    tasks = _tasks()
    announce = next(t for t in tasks if "REPLACED" in str(t.get("ansible.builtin.debug", {}).get("msg", "")))
    assert any(_KIND in c and "==" in c and _NOT in c for c in announce["when"])


def test_the_kind_probe_runs_between_the_read_and_the_keep() -> None:
    order = [t.get("register") or next(iter(k for k in t if k.startswith("ansible."))) for t in _tasks()]
    assert order.index("_embedding_model_probe") < order.index(_KIND) < order.index("ansible.builtin.set_fact")


def test_an_empty_capability_list_says_nothing_so_the_value_is_kept(tmp_path: Path) -> None:
    assert _run_probe(tmp_path, "AUTOBOT_OLLAMA_HOST=llm-node\n", '{"capabilities": [ ]}')[0] == "unknown"


def _render_messages(defined: dict) -> list[str]:
    """Render every debug message with Ansible's strictness: an undefined variable raises."""
    import jinja2

    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    probe = {"stdout": "phi3:mini"}
    ctx = {"_embedding_model_probe": probe, **defined}
    return [
        env.from_string(t["ansible.builtin.debug"]["msg"]).render(ctx) for t in _tasks() if "ansible.builtin.debug" in t
    ]


@pytest.mark.parametrize("defined", [{}, {"backend_embedding_model": "canonical:embed"}])
def test_the_messages_render_where_the_role_never_defines_the_variable(defined: dict) -> None:
    # Three of the four include sites are roles that never set backend_embedding_model; the
    # template falls back to its own default there. A message that needs it would fail the update.
    rendered = _render_messages(defined)
    assert all("phi3:mini" in m for m in rendered)


def test_a_replacement_is_recorded_and_the_template_then_ignores_a_predefined_value() -> None:
    import jinja2

    replace = next(
        t
        for t in _tasks()
        if "ansible.builtin.set_fact" in t and any(_KIND in c and "==" in c and _NOT in c for c in t["when"])
    )
    assert replace["ansible.builtin.set_fact"] == {"embedding_model_replaced": True}
    template = (repo_root() / "autobot-slm-backend/ansible/roles/backend/templates/backend.env.j2").read_text(
        encoding="utf-8"
    )
    line = "\n".join(
        ln
        for ln in template.splitlines()
        if ln.startswith("AUTOBOT_EMBEDDING_MODEL=") or "embedding_model_replaced" in ln
    )
    env = jinja2.Environment(trim_blocks=True)
    env.globals["ollama_default_embedding_model"] = "canonical:embed"
    render = env.from_string(line).render
    assert render(backend_embedding_model="phi3:mini").strip() == "AUTOBOT_EMBEDDING_MODEL=phi3:mini"
    replaced = render(backend_embedding_model="phi3:mini", embedding_model_replaced=True).strip()
    assert replaced == "AUTOBOT_EMBEDDING_MODEL=canonical:embed"
    assert render().strip() == replaced


def test_a_file_with_a_blank_model_does_not_name_the_server(tmp_path: Path) -> None:
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text('AUTOBOT_EMBEDDING_MODEL=""\nAUTOBOT_OLLAMA_HOST=node-a\n', encoding="utf-8")
    second.write_text("AUTOBOT_EMBEDDING_MODEL=phi3:mini\nAUTOBOT_OLLAMA_HOST=node-b\n", encoding="utf-8")
    _, url = _run_cmd(tmp_path, f"{first} {second}", "")
    assert url == "http://node-b:11434/api/show"


def test_host_and_port_are_read_from_the_file_the_model_came_from(tmp_path: Path) -> None:
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text("AUTOBOT_EMBEDDING_MODEL=phi3:mini\nAUTOBOT_OLLAMA_HOST=node-a\n", encoding="utf-8")
    second.write_text("AUTOBOT_OLLAMA_HOST=node-b\nAUTOBOT_OLLAMA_PORT=7\n", encoding="utf-8")
    _, url = _run_cmd(tmp_path, f"{first} {second}", "")
    assert url == "http://node-a:11434/api/show"
