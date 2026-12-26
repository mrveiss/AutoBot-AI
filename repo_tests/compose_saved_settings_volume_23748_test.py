# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every service on the backend image reads one persistent copy of the saved settings (#23748).

``ConfigManager`` keeps them in ``<project root>/config``. Off a volume, a recreated container lost them
and the worker never saw the speech provider an admin had saved, "none" included.
"""

from __future__ import annotations

import re

from repo_tests._compose_files import load_yaml_mapping
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_lines

_ROOT = repo_root()
_BACKEND_IMAGE = "autobot/backend"


def _settings_dir() -> str:
    """The directory ``ConfigManager`` uses in the image: its default under the image's project root."""
    dockerfile = (_ROOT / "docker/backend/Dockerfile").read_text(encoding="utf-8")
    manager = (_ROOT / "autobot-backend/config/manager.py").read_text(encoding="utf-8")
    root = re.search(r"^ENV AUTOBOT_PROJECT_ROOT=(\S+)", dockerfile, re.M)
    name = re.search(r'config_dir: str = "([^"]+)"', manager)
    assert root and name, "the settings directory can no longer be derived; update this test"
    return f"{root[1]}/{name[1]}"


def _settings_sources(services: dict, target: str) -> dict[str, str | None]:
    """What each backend-image service mounts at *target*; None when nothing is."""
    found = {}
    for name, service in services.items():
        if not str(service.get("image", "")).startswith(_BACKEND_IMAGE):
            continue
        mounts = [str(volume).split(":") for volume in service.get("volumes") or []]
        found[name] = next((m[0] for m in mounts if len(m) > 1 and m[1] == target), None)
    return found


def test_the_backend_the_worker_and_the_scheduler_mount_one_settings_volume() -> None:
    compose = load_yaml_mapping(_ROOT / "docker-compose.yml")
    sources = _settings_sources(compose["services"], _settings_dir())
    assert len(sources) >= 3, f"enumeration collapsed: {sources}"
    assert None not in sources.values(), f"no settings volume: {sources}"
    assert len(set(sources.values())) == 1, f"services read different settings: {sources}"
    assert set(sources.values()) <= set(compose["volumes"]), "the settings volume is not a declared named volume"


def test_the_hardened_overlay_does_not_keep_the_settings_in_memory() -> None:
    """A tmpfs there loses them at every restart, and compose refuses two mounts on one path."""
    services = load_yaml_mapping(_ROOT / "docker-compose.hardened.yml")["services"]
    in_memory = {name: service["tmpfs"] for name, service in services.items() if service.get("tmpfs")}
    assert {"autobot-backend", "autobot-worker"} <= set(in_memory), "the overlay no longer lists these tmpfs mounts"
    clashing = [name for name, paths in in_memory.items() if _settings_dir() in {p.split(":")[0] for p in paths}]
    assert clashing == []


def test_the_image_creates_the_settings_directory_for_its_own_user() -> None:
    dockerfile = "\n".join(line.text for line in code_lines(_ROOT / "docker/backend/Dockerfile"))
    step = re.search(r"^RUN mkdir -p ([^\\\n]*)(?:.*\\\n)*.*", dockerfile, re.M)
    assert step and _settings_dir() in step[1].split(), "the image does not create the settings directory"
    owned = re.search(r"chown -R autobot:autobot ([^\\\n]*)", step[0])
    root = _settings_dir().rsplit("/", 1)[0]
    assert owned and root in owned[1].split(), "a fresh volume would belong to root"


def test_a_service_without_the_volume_is_reported() -> None:
    mounted = {"image": "autobot/backend:latest", "volumes": ["settings:/app/config"]}
    services = {"a": mounted, "b": {**mounted, "volumes": ["data:/app/data"]}, "c": {"image": "redis:7"}}
    assert _settings_sources(services, "/app/config") == {"a": "settings", "b": None}
