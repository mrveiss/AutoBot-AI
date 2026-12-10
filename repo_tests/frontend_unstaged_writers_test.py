# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No frontend build writes the unserved default ``dist/`` (#15889).

A build with no ``--outDir`` writes vite's default ``dist/``, a directory nothing serves since nginx serves
the ``current`` symlink (#15610): the sync reports success and the served bundle stays old, and the next
build recreates the legacy ``dist/`` the staged publish removes (#15648). The two role post-sync commands
and the drift resolve's rebuild therefore go through the one staged publish. Every check is positive: the
file must carry the publish call, so a moved or emptied file fails instead of passing vacuously.
"""

import re

from repo_tests._paths import repo_root

REPO_ROOT = repo_root()
_BACKEND = REPO_ROOT / "autobot-slm-backend"
_REGISTRY = _BACKEND / "services" / "role_registry.py"
_PUBLISH_CMD = _BACKEND / "services" / "deploy_artifacts.py"
_CODE_SYNC = _BACKEND / "api" / "code_sync.py"
_ROLE_JSON = _BACKEND / "ansible" / "roles" / "slm_manager" / "templates" / "role.json.j2"
_HELPER = REPO_ROOT / "autobot-infrastructure" / "autobot-slm-frontend" / "templates" / "build-publish-slm-frontend.sh"


def _text(path) -> str:
    assert path.is_file(), f"{path} is missing or moved"
    return path.read_text(encoding="utf-8")


def test_each_frontend_role_post_sync_publishes_through_the_staged_helper() -> None:
    text = _text(_REGISTRY)
    posts = re.findall(r'"post_sync_cmd":\s*(staged_frontend_publish\([^)]*\))', text)
    assert posts == [
        'staged_frontend_publish(_BASE_DIR, "autobot-slm-frontend")',
        'staged_frontend_publish(_BASE_DIR, "autobot-frontend", "build")',
    ], f"the SLM and user frontend roles must post-sync through the staged publish, found {posts}"


_POST_SYNC_LITERALS = re.compile(r'"post_sync_cmd":\s*\(?((?:\s*f?"[^"]*")+)')


def _post_sync_commands(text: str) -> list[str]:
    """The COMPLETE value of each literal ``post_sync_cmd``: adjacent string literals are one command in Python."""
    return ["".join(re.findall(r'"([^"]*)"', run)) for run in _POST_SYNC_LITERALS.findall(text)]


def _bare_builds(commands: list[str]) -> list[str]:
    return [cmd for cmd in commands if re.search(r"npm run build", cmd)]


def test_no_role_post_sync_runs_a_bare_npm_build() -> None:
    commands = _post_sync_commands(_text(_REGISTRY))
    assert commands, "no literal post_sync_cmd found -- the scan itself is broken"
    bare = _bare_builds(commands)
    assert not bare, f"these post_sync_cmds build into the unserved dist/: {bare}"


_INSTALL_ONLY = '"post_sync_cmd": ("cd /x && npm install"\n  " && touch /y"),'
_INSTALL_THEN_BARE_BUILD = '"post_sync_cmd": ("cd /x && npm install"\n  " && npm run build"),'


def test_the_post_sync_scan_reads_the_whole_command_and_tells_the_contrast_pair_apart() -> None:
    """A bare build in a LATER adjacent literal runs as part of the one command; the first literal alone hides it."""
    assert _post_sync_commands(_INSTALL_ONLY) == ["cd /x && npm install && touch /y"]
    assert _bare_builds(_post_sync_commands(_INSTALL_ONLY)) == []
    assert _bare_builds(_post_sync_commands(_INSTALL_THEN_BARE_BUILD)) == ["cd /x && npm install && npm run build"]


def test_the_drift_resolve_rebuild_publishes_instead_of_spawning_npm() -> None:
    text = _text(_CODE_SYNC)
    start = text.index("async def _build_npm_frontend_for_component(")
    body = text[start : text.index("\nasync def ", start + 10)]
    assert "_publish_frontend_build(frontend_dir, build_script" in body, "the drift rebuild no longer publishes"
    assert "create_subprocess_exec" not in body, "the drift rebuild spawns its own build, into the default dist/"


def test_the_helper_takes_the_build_script_the_registry_passes() -> None:
    assert "SLM_FRONTEND_BUILD_SCRIPT" in _text(_HELPER), "the helper no longer takes a build script override"
    assert "SLM_FRONTEND_BUILD_SCRIPT=" in _text(_PUBLISH_CMD), "the post-sync command no longer passes the script"


def test_the_slm_manager_role_descriptor_describes_the_staged_publish() -> None:
    text = _text(_ROLE_JSON)
    assert "build_publish_slm_frontend.yml" in text and "current" in text, "role.json.j2 no longer names the publish"
