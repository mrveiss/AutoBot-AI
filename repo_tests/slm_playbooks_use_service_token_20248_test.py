# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""No playbook, role or script logs in to the SLM as a person (#20248).

Playbooks authenticate with a service token: ``_shared/tasks/slm_api_auth.yml``. The guard sees one
thing only: a line holding the literal ``auth/login``. A login whose route is built from variables,
or that goes to another login route, passes unseen. Every file that holds such a line is listed in
:data:`_KNOWN` with how many it holds and why, so a new one fails, in a new file or an old one.

Swept: the ansible tree, ``scripts/``, ``autobot-infrastructure/``, the SLM's own scripts and
``install.sh``; ``.yml``, ``.yaml``, ``.j2``, ``.sh`` and ``.py``, test files excluded. Comment
lines are not counted. Not swept: CI workflows, and the two backends' own product code.
"""

from __future__ import annotations

import re

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-slm-backend/ansible", "autobot-slm-backend/scripts", "autobot-infrastructure", "scripts")
_SUFFIXES = (".yml", ".yaml", ".j2", ".sh", ".py")
_SHARED = "autobot-slm-backend/ansible/_shared/tasks/slm_api_auth.yml"
_LOGIN_ROUTE = re.compile(r"auth/login\b")

#: file -> (lines naming the login route, why each may stay)
_KNOWN = {
    _SHARED: (1, "the login for an SLM from before service tokens; goes when no supported version is one"),
    "install.sh": (1, "first install: registers the node with the admin password it has just set"),
    "scripts/ci/clean_install_check.sh": (1, "proves the administrator's own login works"),
    "autobot-infrastructure/shared/scripts/post_install_self_check.py": (1, "proves the login works after install"),
}


def _tracked(root, *patterns: str) -> list[str]:
    try:
        return list(tracked_paths(root, *patterns))
    except EmptyEnumeration:
        return []


def _is_swept(rel: str) -> bool:
    return rel.endswith(_SUFFIXES) and not re.search(r"(^|/)test_[^/]*\.py$|_test\.(py|sh)$", rel)


def _swept(root) -> list[str]:
    found = [rel for prefix in _ROOTS for rel in _tracked(root, prefix) if _is_swept(rel)]
    return sorted(found + _tracked(root, "install.sh"))


def _reference_count(root) -> int:
    """The same population counted from the whole tracked tree, so a broken pathspec cannot hide in both."""
    prefixes = tuple(f"{prefix}/" for prefix in _ROOTS)
    listed = _tracked(root)
    return sum(1 for rel in listed if rel == "install.sh" or (rel.startswith(prefixes) and _is_swept(rel)))


REACH = declare(
    "slm-playbooks-use-service-token",
    discover=_swept,
    reference=_reference_count,
    min_fraction=0.95,
    what="playbooks, roles and scripts searched for a login to the SLM",
    roots=(*_ROOTS, "install.sh"),
)


def login_lines(text: str) -> int:
    """Lines of *text* that name the login route, comments aside."""
    return sum(1 for line in text.splitlines() if _LOGIN_ROUTE.search(line) and not line.lstrip().startswith("#"))


def unexpected(counts: dict[str, int]) -> dict[str, int]:
    """The files whose count of login lines is above what :data:`_KNOWN` allows."""
    return {rel: n for rel, n in counts.items() if n > _KNOWN.get(rel, (0, ""))[0]}


def _counts() -> dict[str, int]:
    root = repo_root()
    return {
        rel: login_lines((root / rel).read_text(encoding="utf-8", errors="replace")) for rel in REACH.examined(root)
    }


def test_no_new_login_as_a_person() -> None:
    counts = _counts()
    assert counts.get(_SHARED) == 1, f"the sweep no longer reads {_SHARED} or no longer matches its login"
    assert not unexpected(counts), f"log in to the SLM through {_SHARED} (#20248): {unexpected(counts)}"


def test_every_listed_file_still_holds_its_lines() -> None:
    counts = _counts()
    stale = {rel: n for rel, (n, _why) in _KNOWN.items() if counts.get(rel) != n}
    assert not stale, f"update _KNOWN, the count changed: {stale}"


def test_contrast_the_detector_fires_on_a_planted_login_and_not_on_a_comment() -> None:
    planted = '    url: "{{ slm_api_url }}/api/auth/login"\n'
    assert login_lines(planted) == 1
    assert login_lines("# POST /api/auth/login\n") == 0
    assert unexpected({"autobot-slm-backend/ansible/roles/x/tasks/main.yml": 1}) and unexpected({_SHARED: 2})
