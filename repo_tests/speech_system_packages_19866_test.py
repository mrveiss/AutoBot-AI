# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19866: speech's run-time system packages are declared once, and the image and the role read that file."""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_LIST = "autobot-backend/media/audio/system-packages.txt"
_ROLE = "autobot-slm-backend/ansible/roles/backend"


def _read(relative: str) -> str:
    return (repo_root() / relative).read_text(encoding="utf-8")


def _declared() -> list[str]:
    lines = (line.strip() for line in _read(_LIST).splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def test_the_list_holds_what_speech_needs_to_run() -> None:
    assert _declared() == ["ffmpeg", "libsndfile1", "espeak-ng", "espeak-ng-data"]


def test_the_role_names_the_list_and_installs_what_it_reads() -> None:
    defaults = yaml.safe_load(_read(f"{_ROLE}/defaults/main.yml"))
    assert any(path.endswith(_LIST) for path in defaults["backend_system_package_lists"])

    tasks = _read(f"{_ROLE}/tasks/main.yml")
    assert 'loop: "{{ backend_system_package_lists }}"' in tasks
    assert 'name: "{{ _backend_declared_packages }}"' in tasks


def test_neither_installer_restates_a_declared_package() -> None:
    restated = []
    for relative in (f"{_ROLE}/tasks/main.yml", "docker/backend/Dockerfile"):
        words = {
            word for line in _read(relative).splitlines() if not line.lstrip().startswith("#") for word in line.split()
        }
        restated += [f"{relative}: {name}" for name in _declared() if name in words]

    assert restated == []


def test_the_image_reads_the_list() -> None:
    dockerfile = _read("docker/backend/Dockerfile")

    assert f"COPY {_LIST} /tmp/system-packages-speech.txt" in dockerfile
    assert "/tmp/system-packages-speech.txt)" in dockerfile
