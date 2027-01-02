# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24379: the speech library is declared with one version, and pocketsphinx is left out on purpose."""

from __future__ import annotations

from repo_tests._paths import repo_root
from repo_tests.declared_distributions import declared_distributions

_MEDIA = "autobot-backend/requirements-media.txt"
_CI = "requirements-ci/ai-ml.txt"
_CONSTRAINTS = "constraints/shared.txt"


def _requirements(relative: str, name: str) -> list[str]:
    """The lines of *relative* that name the distribution *name*, without their comments."""
    text = (repo_root() / relative).read_text(encoding="utf-8")
    lines = (line.split("#")[0].strip() for line in text.splitlines())
    return [line for line in lines if line.lower().startswith(name.lower())]


def test_the_library_is_named_bare_and_without_extras_where_it_is_installed() -> None:
    """An extra would bring the client of an outside service with it."""
    for relative in (_MEDIA, _CI):
        assert _requirements(relative, "SpeechRecognition") == ["SpeechRecognition"], relative


def test_its_version_is_declared_once_in_the_constraints() -> None:
    (line,) = _requirements(_CONSTRAINTS, "SpeechRecognition")
    assert line.startswith("SpeechRecognition==")


def test_pocketsphinx_is_declared_nowhere_and_the_reason_is_recorded() -> None:
    declared, manifests = declared_distributions(repo_root())

    assert manifests and "speechrecognition" in declared
    assert "pocketsphinx" not in declared
    assert "pocketsphinx, which local Sphinx recognition needs, is left out" in (repo_root() / _MEDIA).read_text(
        encoding="utf-8"
    )
