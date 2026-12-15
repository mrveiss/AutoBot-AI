# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A vault refusal fails only the playbooks that consume the deploy secrets (#22630).

Consumers are derived from the ansible tree (the playbook plus the roles/files it reaches), never listed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import types
from pathlib import Path

import pytest

import services

_SOURCE = Path(__file__).resolve().parent / "ansible_secrets.py"
_VALUE = "value-that-must-not-appear"  # nosec B105  # test fixture


class _VaultError(Exception):
    """Stands in for ``services.slm_vault.SlmVaultError``."""


def _load(monkeypatch, retrieve=None):
    @contextlib.asynccontextmanager
    async def _session():
        yield object()

    fakes = {
        "database": types.SimpleNamespace(db_service=types.SimpleNamespace(session=_session)),
        "slm_vault": types.SimpleNamespace(SlmVaultError=_VaultError),
        "system_secrets_vault": types.SimpleNamespace(retrieve_secret=retrieve),
    }
    for name, fake in fakes.items():  # ``from services import <name>`` binds the package attribute, no import
        monkeypatch.setattr(services, name, fake, raising=False)
    spec = importlib.util.spec_from_file_location("_ansible_secrets_consumers", _SOURCE)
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


def _refusal(module, root, playbook):
    """The failure result a consumer's run gets: the raise from ``resolve_deploy_secrets`` through ``refusal_result``."""
    with pytest.raises(module.DeploySecretUnavailable) as raised:
        asyncio.run(module.resolve_deploy_secrets(root, playbook))
    return module.refusal_result(raised.value)


def _refusing(module, monkeypatch):
    async def refuse():
        raise module.DeploySecretRefused("hf_token", _VaultError(f"cannot open {_VALUE}"))

    monkeypatch.setattr(module, "fetch_deploy_secrets", refuse)


def test_consumer_plus_refusal_is_a_failure_result_naming_the_key_never_the_value(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _refusing(module, monkeypatch)
    failure = _refusal(module, root, "direct.yml")
    assert failure["success"] is False and failure["returncode"] == -1 and failure["timed_out"] is False
    assert "'hf_token'" in failure["output"] and failure["output"].startswith("Error: ")
    assert _VALUE not in failure["output"]


def test_non_consumer_plus_refusal_runs_with_no_secrets_and_logs_the_key(monkeypatch, tmp_path, caplog):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _refusing(module, monkeypatch)
    with caplog.at_level("WARNING"):
        assert asyncio.run(module.resolve_deploy_secrets(root, "reboot.yml")) == {}
    assert "hf_token" in caplog.text and _VALUE not in caplog.text


def test_no_refusal_passes_the_secrets_through(monkeypatch, tmp_path):
    async def retrieve(_session, key):
        return "v" if key == "hf_token" else None

    module = _load(monkeypatch, retrieve)
    assert asyncio.run(module.resolve_deploy_secrets(_tree(tmp_path), "direct.yml")) == {"tts_hf_token": "v"}


def test_a_database_error_inside_the_vault_refuses_rather_than_degrading(monkeypatch, tmp_path):
    async def retrieve(_session, _key):
        raise _VaultError("database error while checking the entry")  # what _scoped maps SQLAlchemyError to

    module = _load(monkeypatch, retrieve)
    assert "database" in _refusal(module, _tree(tmp_path), "via-role.yml")["output"]


def _unavailable(module, monkeypatch, key="hf_token"):
    async def fail():
        raise module.DeploySecretUnavailable(key, ConnectionError(_VALUE))

    monkeypatch.setattr(module, "fetch_deploy_secrets", fail)


def test_consumer_plus_a_non_vault_error_is_a_failure_naming_the_key_never_empty_secrets(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    _unavailable(module, monkeypatch)
    failure = _refusal(module, _tree(tmp_path), "direct.yml")
    assert failure["success"] is False and failure["returncode"] == -1
    assert "'hf_token'" in failure["output"] and "ConnectionError" in failure["output"]
    assert _VALUE not in failure["output"]


def test_consumer_plus_an_error_before_any_key_says_the_secrets_are_unavailable(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    _unavailable(module, monkeypatch, key=None)
    failure = _refusal(module, _tree(tmp_path), "direct.yml")
    assert "deploy secrets unavailable" in failure["output"] and "ConnectionError" in failure["output"]


def test_non_consumer_plus_a_non_vault_error_runs_with_no_secrets_and_one_warning(monkeypatch, tmp_path, caplog):
    module = _load(monkeypatch)
    _unavailable(module, monkeypatch)
    with caplog.at_level("WARNING"):
        assert asyncio.run(module.resolve_deploy_secrets(_tree(tmp_path), "reboot.yml")) == {}
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    assert _VALUE not in caplog.text


def _consumes(module, root: Path, playbook: str, text: str) -> bool:
    _write(root, playbook, text)
    return module.consumes_deploy_secrets(root, root / playbook)


_TAGS_LIST = "- hosts: all\n  roles:\n    - role: other\n  tags:\n    - tts-worker\n"
_ROLES_DICT = "- hosts: all\n  roles:\n    - role: tts-worker\n      tags:\n        - x\n"
_ROLES_FLOW = "- hosts: all\n  roles:\n    - { role: tts-worker, tags: [x] }\n"
_ROLES_NAME = "- hosts: all\n  roles:\n    - name: tts-worker\n"
_CALL_BLOCK = "- hosts: all\n  tasks:\n    - ansible.builtin.import_role:\n        name: tts-worker  # w\n"
_CALL_INLINE = "- hosts: all\n  tasks:\n    - include_role: name=tts-worker tasks_from=main\n"


def test_a_list_item_equal_to_a_role_name_outside_a_roles_block_is_not_a_role_reference(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/other/tasks/main.yml", "- debug: msg=x\n")
    assert not _consumes(module, root, "tags.yml", _TAGS_LIST)
    loop = "- hosts: all\n  tasks:\n    - debug: msg={{ item }}\n      loop:\n        - tts-worker\n"
    assert not _consumes(module, root, "loop.yml", loop)


def test_every_roles_block_and_include_role_form_is_a_role_reference(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    for i, text in enumerate((_ROLES_DICT, _ROLES_FLOW, _ROLES_NAME, _CALL_BLOCK, _CALL_INLINE)):
        assert _consumes(module, root, f"form{i}.yml", text), text


def test_a_templated_roles_item_is_doubt_and_so_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert _consumes(module, root, "tpl.yml", "- hosts: all\n  roles:\n    - role: '{{ which }}'\n")


def test_a_key_must_start_the_line_prose_mentioning_it_is_not_a_file_reference(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    prose = "- hosts: all\n  tasks:\n    - debug:\n        msg: 'file: x.yml'\n"
    assert not _consumes(module, root, "prose.yml", prose)


def test_a_templated_dynamic_role_scans_the_whole_role_dir_including_defaults(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/vnc/defaults/main.yml", "k: '{{ tts_hf_token }}'\n")
    assert module.consumes_deploy_secrets(root, root / "dynamic-role.yml")


def test_readmes_and_tests_dirs_of_a_role_are_not_scanned(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/vnc/README.md", "uses tts_hf_token\n")
    _write(root, "roles/vnc/tests/test.yml", "k: '{{ tts_hf_token }}'\n")
    _write(root, "roles/vnc/files/notes.txt", "tts_hf_token\n")
    assert not module.consumes_deploy_secrets(root, root / "dynamic-role.yml")


def _inline_playbook(task: str) -> str:
    return f"- hosts: all\n  tasks:\n    - {task}\n"


def test_inline_src_and_file_args_are_followed_to_their_files(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "c.j2", "{{ tts_hf_token }}\n")
    _write(root, "c.yml", "k: '{{ tts_hf_token }}'\n")
    _write(root, "clean.j2", "nothing\n")
    assert _consumes(module, root, "i1.yml", _inline_playbook("template: src=c.j2 dest=/etc/x"))
    # a key _FILE_REF does not match, so only _INLINE_ARG can follow ``file=``
    assert _consumes(module, root, "i2.yml", _inline_playbook("custom_module: file=c.yml"))
    _write(root, "d.yml", "k: v\n")
    assert not _consumes(module, root, "i2b.yml", _inline_playbook("custom_module: file=d.yml"))
    assert not _consumes(module, root, "i3.yml", _inline_playbook("template: src=clean.j2 dest=/etc/x"))
    assert not _consumes(module, root, "i4.yml", _inline_playbook("copy: src=/etc/hosts dest=/tmp/h"))


def test_a_raw_file_lookup_renders_no_variable_so_it_is_neither_followed_nor_doubt(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "c.j2", "{{ tts_hf_token }}\n")
    for i, call in enumerate(("'c.j2'", "some_var", "'x-' + item + '.yml'", "role_path + '/c.j2'")):
        playbook = _inline_playbook("debug: msg=\"{{ lookup('file', " + call + ') }}"')
        assert not _consumes(module, root, f"f{i}.yml", playbook)


def test_a_template_lookup_follows_a_literal_path_and_is_doubt_otherwise(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "c.j2", "{{ tts_hf_token }}\n")
    _write(root, "clean.j2", "nothing\n")

    def msg(call: str) -> str:
        return _inline_playbook('debug: msg="{{ ' + call + ' }}"')

    assert _consumes(module, root, "t1.yml", msg("lookup('template', 'c.j2')"))
    assert not _consumes(module, root, "t2.yml", msg("lookup('template', 'clean.j2')"))
    assert _consumes(module, root, "t3.yml", msg("lookup('template', some_var)"))
    assert _consumes(module, root, "t4.yml", msg("lookup('template', 'c.j2', errors='ignore')"))
    assert not _consumes(module, root, "t5.yml", msg("lookup('template', 'clean.j2', errors='ignore')"))
    assert _consumes(module, root, "t6.yml", msg("query('template', 'c.j2')"))
    assert _consumes(module, root, "t7.yml", msg("lookup('template', 'x-' + item + '.j2')"))
    # An escaped quote does not close the string, so the comma after it is not an argument split: the
    # first argument is the whole 'a\', clean.j2' string, not the literal 'a\' (doubt, so a consumer).
    assert _consumes(module, root, "t8.yml", msg("lookup('template', 'a\\', clean.j2')"))


def test_a_trailing_comment_with_a_colon_does_not_hide_a_bare_role_item(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert _consumes(module, root, "cm.yml", "- hosts: all\n  roles:\n    - tts-worker  # x: y\n")


def test_an_unexpected_scan_error_is_a_consumer_and_never_raises(monkeypatch, tmp_path, caplog):
    module = _load(monkeypatch)
    root = _tree(tmp_path)

    def boom(*_args):
        raise ValueError(_VALUE)

    monkeypatch.setattr(module, "_referenced_files", boom)
    assert _consumes(module, root, "boom.yml", "- hosts: all\n")
    assert caplog.text.count("unexpected ValueError") == 1 and _VALUE not in caplog.text


def test_a_reference_resolving_outside_the_ansible_tree_is_doubt_and_so_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = tmp_path / "ansible"
    root.mkdir()
    (tmp_path / "outside.yml").write_text("- debug: msg=fine\n", encoding="utf-8")
    assert _consumes(module, root, "escape.yml", "- hosts: all\n  tasks:\n    - include_tasks: ../outside.yml\n")
    assert module.consumes_deploy_secrets(root, root / ".." / "outside.yml")  # the playbook itself is outside


def test_a_role_path_in_a_message_block_is_prose_not_a_role_reference(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/backend/defaults/main.yml", "k: '{{ tts_hf_token }}'\n")
    prose = (
        "- hosts: all\n  tasks:\n    - ansible.builtin.assert:\n        that: [x is defined]\n"
        "        fail_msg: >-\n          x is not defined (roles/backend/defaults/main.yml has it).\n          Set it.\n"
    )
    assert not _consumes(module, root, "msg-prose.yml", prose)


def test_a_role_path_outside_a_message_block_is_still_a_role_reference(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/backend/defaults/main.yml", "k: '{{ tts_hf_token }}'\n")
    path_ref = "- hosts: all\n  tasks:\n    - debug: msg=x\n      with_fileglob: 'roles/backend/defaults/*'\n"
    assert _consumes(module, root, "path-ref.yml", path_ref)


def test_a_shared_task_include_follows_that_one_file_not_the_whole_shared_dir(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/_shared/tasks/plain.yml", "- debug: msg=ok\n")
    _write(root, "roles/_shared/tasks/other.yml", "- debug: msg={{ tts_hf_token }}\n")
    include = "- hosts: all\n  tasks:\n    - include_tasks: ../roles/_shared/tasks/plain.yml\n"
    assert not _consumes(module, root, "playbooks/uses-shared.yml", include)


def test_a_sibling_key_after_a_dash_form_message_block_is_still_scanned(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/backend/defaults/main.yml", "k: '{{ tts_hf_token }}'\n")
    # ``- msg: |`` ends where the same list item's next key starts, so the path on that key still counts.
    dash = (
        "- hosts: all\n  tasks:\n    - msg: |\n        just prose\n" "      with_fileglob: 'roles/backend/defaults/*'\n"
    )
    assert _consumes(module, root, "dash-msg.yml", dash)


_SECRET_VARS = "k: '{{ tts_hf_token }}'\n"


@pytest.mark.parametrize(
    "vars_files",
    (
        "  vars_files:\n    - secret-vars.yml\n",
        "  vars_files:\n    - secret-vars.yml  # the secret\n",
        "  vars_files:\n    - 'secret-vars.yml'\n",
        "  vars_files: [secret-vars.yml]\n",
        "  vars_files: [other.yml, 'secret-vars.yml']  # inline\n",
    ),
)
def test_every_supported_vars_files_list_form_is_followed(monkeypatch, tmp_path, vars_files):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "secret-vars.yml", _SECRET_VARS)
    _write(root, "other.yml", "k: v\n")
    assert _consumes(module, root, "vf.yml", "- hosts: all\n" + vars_files + "  tasks: []\n")


@pytest.mark.parametrize(
    "vars_files",
    (
        "  vars_files: secret-vars.yml\n",
        "  vars_files:\n    - [a.yml, b.yml]\n",
        # A quoted "#" truncates the entry (the strip is quote-unaware on purpose), which must fail closed.
        "  vars_files: ['a #b.yml']\n",
        "  vars_files:\n    - 'a #b.yml'\n",
    ),
)
def test_a_vars_files_form_naming_no_single_file_is_doubt_and_so_a_consumer(monkeypatch, tmp_path, vars_files):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    assert _consumes(module, root, "vf.yml", "- hosts: all\n" + vars_files + "  tasks: []\n")


def test_a_clean_vars_files_entry_is_not_a_consumer(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "clean-vars.yml", "k: v\n")
    assert not _consumes(module, root, "vf.yml", "- hosts: all\n  vars_files: [clean-vars.yml]\n  tasks: []\n")


def test_a_role_entry_file_without_an_extension_is_scanned(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/worker/tasks/main", "- debug: msg={{ tts_hf_token }}\n")
    assert _consumes(module, root, "static.yml", "- hosts: all\n  roles:\n    - worker\n")


def test_a_templated_include_role_reaches_an_extensionless_tasks_file(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "roles/worker/tasks/remove", "- debug: msg={{ tts_hf_token }}\n")
    assert module.consumes_deploy_secrets(root, root / "dynamic-role.yml")


def test_a_leading_unknown_template_directory_is_doubt_not_a_deleted_prefix(monkeypatch, tmp_path):
    """``{{ selected_dir }}/render.yml`` must not resolve to a clean ``render.yml`` beside the playbook."""
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "render.yml", "- debug: msg=clean\n")
    play = "- hosts: all\n  tasks:\n    - include_tasks: '{{ selected_dir }}/render.yml'\n"
    assert _consumes(module, root, "sel.yml", play)


def test_a_leading_playbook_dir_is_still_resolved_to_the_tree(monkeypatch, tmp_path):
    module = _load(monkeypatch)
    root = _tree(tmp_path)
    _write(root, "render.yml", "- debug: msg=clean\n")
    assert not _consumes(
        module, root, "pd.yml", "- hosts: all\n  tasks:\n    - include_tasks: '{{ playbook_dir }}/render.yml'\n"
    )
