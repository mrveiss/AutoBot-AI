# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One declaration of the SLM locale generator's inputs, one build entry point (#22744).

Every sync (self-sync, ansible, sync-frontend.sh, bootstrap-slm.sh) delivers the paths in
``autobot-slm-frontend/scripts/locale-inputs.txt`` and the build's entry point ``scripts/gen-locales.sh`` verifies
them; none keeps its own copy of the list or its own interpreter plumbing.
"""

from __future__ import annotations

import json

from repo_tests._paths import repo_root

_ROOT = repo_root()
_DECLARATION = "autobot-slm-frontend/scripts/locale-inputs.txt"
#: Each reads the declaration instead of naming a path.
_READERS = (
    "autobot-slm-frontend/scripts/gen-locales.sh",
    "autobot-slm-backend/services/slm_locale_inputs.py",
    "autobot-slm-backend/ansible/roles/_shared/tasks/slm_locales.yml",
    "scripts/lib/slm_locale_inputs.sh",
)
#: Where a copy of the list or of the interpreter choice must not reappear.
_NO_COPIES = (
    *_READERS[1:],
    "sync-frontend.sh",
    "autobot-infrastructure/autobot-slm-backend/scripts/bootstrap-slm.sh",
    "autobot-slm-backend/ansible/roles/_shared/tasks/build_publish_slm_frontend.yml",
    "autobot-slm-backend/services/slm_frontend_build.py",
    "autobot-slm-backend/services/role_registry.py",
)


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _declared() -> list[str]:
    lines = (ln.strip() for ln in _text(_DECLARATION).splitlines())
    return [ln for ln in lines if ln and not ln.startswith("#")]


def test_every_declared_input_exists_in_the_repo() -> None:
    assert _declared(), "the declaration is empty"
    missing = [rel for rel in _declared() if not (_ROOT / rel).exists()]
    assert not missing, f"declared but not in the repo: {missing}"


def test_every_reader_names_the_declaration() -> None:
    unread = [rel for rel in _READERS if "locale-inputs.txt" not in _text(rel)]
    assert not unread, f"does not read {_DECLARATION}: {unread}"


def test_no_sync_keeps_its_own_copy_of_the_list_or_the_interpreter() -> None:
    offenders = []
    for rel in _NO_COPIES:
        text = _text(rel)
        offenders += [f"{rel}: {path}" for path in _declared() if path in text]
        if "AUTOBOT_PYTHON" in text:
            offenders.append(f"{rel}: AUTOBOT_PYTHON")
    assert not offenders, f"the list / interpreter belongs to the entry point only: {offenders}"


def test_the_entry_point_is_the_prebuild_hook_of_build_slm() -> None:
    scripts = json.loads(_text("autobot-slm-frontend/package.json"))["scripts"]

    assert scripts["prebuild:slm"] == "npm run gen:locales"
    assert scripts["gen:locales"] == "sh scripts/gen-locales.sh"
    for hook in ("pretype-check", "precheck:locales"):
        assert scripts[hook] == "npm run gen:locales", f"{hook} reads the generated locales"
