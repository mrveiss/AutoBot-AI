# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19866: speech's run-time system packages are declared once, and the image and the role read that file."""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root
from repo_tests.backend_role_tasks import ROLE as _ROLE
from repo_tests.backend_role_tasks import walk

from tools.lint._comment_syntax import code_lines, code_text

_LIST = "autobot-backend/media/audio/system-packages.txt"
_IN_IMAGE = "/tmp/system-packages-speech.txt"  # nosec B108  # a path inside the image, never opened here


def _read(relative: str) -> str:
    return (repo_root() / relative).read_text(encoding="utf-8")


def _words(relative: str) -> list[str]:
    """What the file says outside its comments."""
    return code_text(_read(relative), name=relative).split()


def _role_installs_the_lists(text: str) -> bool:
    """Whether a task reads each list and another gives what was read to the package manager."""
    tasks = list(walk(yaml.safe_load(text)))
    read = [t for t in tasks if t.get("loop") == "{{ backend_system_package_lists }}"]
    apt = [t["ansible.builtin.apt"] for t in tasks if isinstance(t.get("ansible.builtin.apt"), dict)]
    return any("_backend_declared_packages" in (t.get("ansible.builtin.set_fact") or {}) for t in read) and any(
        module.get("name") == "{{ _backend_declared_packages }}" for module in apt
    )


def _image_installs_the_list(dockerfile: str) -> bool:
    """Whether the image copies the list and reads it in a command; a comment line is neither."""
    lines = [line.text for line in code_lines(dockerfile, name="Dockerfile")]
    copied = any(line.split() == ["COPY", _LIST, _IN_IMAGE] for line in lines)
    return copied and any(f"{_IN_IMAGE})" in line for line in lines)


def _declared() -> list[str]:
    return _words(_LIST)


def test_the_list_holds_what_speech_needs_to_run() -> None:
    assert _declared() == ["ffmpeg", "flac", "libsndfile1", "espeak-ng", "espeak-ng-data"]


def test_the_role_names_the_list_and_installs_what_it_reads() -> None:
    defaults = yaml.safe_load(_read(f"{_ROLE}/defaults/main.yml"))
    assert any(path.endswith(_LIST) for path in defaults["backend_system_package_lists"])

    assert _role_installs_the_lists(_read(f"{_ROLE}/tasks/system_packages.yml"))


def test_neither_installer_restates_a_declared_package() -> None:
    restated = []
    installers = (f"{_ROLE}/tasks/main.yml", f"{_ROLE}/tasks/system_packages.yml", "docker/backend/Dockerfile")
    for relative in installers:
        words = set(_words(relative))
        restated += [f"{relative}: {name}" for name in _declared() if name in words]

    assert restated == []


def test_the_bare_metal_installer_brings_flac() -> None:
    """#24379: it does not read the list, and on aarch64 the Google recogniser needs an installed flac."""
    assert "flac" in _words("autobot-infrastructure/shared/scripts/install-bare-metal.sh")


def test_the_image_reads_the_list() -> None:
    assert _image_installs_the_list(_read("docker/backend/Dockerfile"))


def _commented(text: str) -> str:
    return "".join(f"# {line}\n" for line in text.splitlines())


def test_a_step_that_is_only_a_comment_installs_nothing() -> None:
    read = """\
- ansible.builtin.set_fact: {_backend_declared_packages: "{{ lookup('file', item) }}"}
  loop: "{{ backend_system_package_lists }}"
"""
    install = """\
- block:
    - ansible.builtin.apt: {name: "{{ _backend_declared_packages }}"}
"""
    assert _role_installs_the_lists(read + install)
    assert not _role_installs_the_lists(_commented(read) + install)
    assert not _role_installs_the_lists(read + _commented(install))

    copy = f"COPY {_LIST} {_IN_IMAGE}\n"
    run = f"RUN apt-get install -y $(grep -vE '^(#|$)' {_IN_IMAGE})\n"
    assert _image_installs_the_list(copy + run)
    assert not _image_installs_the_list(_commented(copy) + run)
    assert not _image_installs_the_list(copy + _commented(run))
