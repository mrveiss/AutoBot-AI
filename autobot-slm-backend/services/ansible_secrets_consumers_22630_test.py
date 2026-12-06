# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A vault refusal fails only the playbooks that consume the deploy secrets (#22630).

Consumers are derived from the ansible tree (the playbook plus the roles/files it reaches), never listed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import sys
import types
from pathlib import Path

_SOURCE = Path(__file__).resolve().parent / "ansible_secrets.py"
_VALUE = "value-that-must-not-appear"  # nosec B105  # test fixture


class _VaultError(Exception):
    """Stands in for ``services.slm_vault.SlmVaultError``."""


def _load(monkeypatch, retrieve=None):
    @contextlib.asynccontextmanager
    async def _session():
        yield object()

    fakes = {
        "services.database": types.SimpleNamespace(db_service=types.SimpleNamespace(session=_session)),
        "services.slm_vault": types.SimpleNamespace(SlmVaultError=_VaultError),
        "services.system_secrets_vault": types.SimpleNamespace(retrieve_secret=retrieve),
    }
    for name, module in fakes.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("_ansible_secrets_consumers_22630", _SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _tree(root: Path) -> Path:
    _write(root, "reboot.yml", "- hosts: all\n  tasks:\n    - ansible.builtin.reboot:\n")
    _write(root, "direct.yml", "- hosts: all\n  vars:\n    k: '{{ tts_hf_token }}'\n")
    _write(root, "via-role.yml", "- hosts: all\n  roles:\n    - tts-worker\n")
    _write(root, "roles/tts-worker/templates/w.env.j2", "HF={{ tts_hf_token }}\n")
    _write(root, "roles/tts-worker/tasks/main.yml", "- ansible.builtin.template:\n    src: w.env.j2\n")
    _write(root, "via-include.yml", "- hosts: all\n  tasks:\n    - include_tasks: shared/render.yml\n")
    _write(root, "shared/render.yml", "- debug: msg={{ prometheus_scrape_token }}\n")
    _write(root, "via-dynamic.yml", "- hosts: all\n  tasks:\n    - include_tasks: 'x-{{ item }}.yml'\n")
    _write(root, "dynamic-role.yml", _DYNAMIC_ROLE)
    _write(root, "roles/vnc/tasks/remove.yml", "- debug: msg=bye\n")
    return root


_DYNAMIC_ROLE = (
    "- hosts: all\n  tasks:\n    - ansible.builtin.include_role:\n        name: '{{ role_name }}'\n"
    "        tasks_from: remove\n      when: true\n"
)


def test_a_playbook_naming_a_secret_var_directly_is_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert module.consumes_deploy_secrets(root, root / "direct.yml")


def test_a_playbook_reaching_a_secret_var_through_a_role_or_an_include_is_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert module.consumes_deploy_secrets(root, root / "via-role.yml")
    assert module.consumes_deploy_secrets(root, root / "via-include.yml")


def test_a_playbook_that_never_reaches_a_secret_var_is_not_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert not module.consumes_deploy_secrets(root, root / "reboot.yml")
    assert not module.consumes_deploy_secrets(root, root / "dynamic-role.yml")  # tasks_from: remove reaches no secret


def test_doubt_is_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert module.consumes_deploy_secrets(root, root / "missing.yml")  # unreadable
    assert module.consumes_deploy_secrets(root, root / "via-dynamic.yml")  # templated include cannot be followed


def _refusing(module, monkeypatch):
    async def refuse():
        raise module.DeploySecretRefused("hf_token", _VaultError(f"cannot open {_VALUE}"))

    monkeypatch.setattr(module, "fetch_deploy_secrets", refuse)


def test_consumer_plus_refusal_is_a_failure_result_naming_the_key_never_the_value(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _refusing(module, monkeypatch)
    secrets, failure = asyncio.run(module.resolve_deploy_secrets(root, "direct.yml"))
    assert secrets == {}
    assert failure["success"] is False and failure["returncode"] == -1 and failure["timed_out"] is False
    assert "'hf_token'" in failure["output"] and failure["output"].startswith("Error: ")
    assert _VALUE not in failure["output"]


def test_non_consumer_plus_refusal_runs_with_no_secrets_and_logs_the_key(monkeypatch, tmp_path, caplog):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _refusing(module, monkeypatch)
    with caplog.at_level("WARNING"):
        assert asyncio.run(module.resolve_deploy_secrets(root, "reboot.yml")) == ({}, None)
    assert "hf_token" in caplog.text and _VALUE not in caplog.text


def test_no_refusal_passes_the_secrets_through(monkeypatch, tmp_path):
    async def retrieve(_session, key):
        return "v" if key == "hf_token" else None

    module = _load(monkeypatch, retrieve)
    assert asyncio.run(module.resolve_deploy_secrets(_tree(tmp_path), "direct.yml")) == ({"tts_hf_token": "v"}, None)


def test_a_database_error_inside_the_vault_refuses_rather_than_degrading(monkeypatch, tmp_path):
    async def retrieve(_session, _key):
        raise _VaultError("database error while checking the entry")  # what _scoped maps SQLAlchemyError to

    module = _load(monkeypatch, retrieve)
    secrets, failure = asyncio.run(module.resolve_deploy_secrets(_tree(tmp_path), "via-role.yml"))
    assert secrets == {} and failure is not None and "database" in failure["output"]
