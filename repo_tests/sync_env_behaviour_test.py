# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""sync-env.sh behaviour on fixture trees: marker guard, legacy migration, generation failure (#18566).

Each test copies the script into a throw-away project tree (the script derives its root from its own
location), so nothing outside ``tmp_path`` is read or written.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh"
_BEGIN = "# >>> sync-env managed block"
_END = "# <<< sync-env managed block"
_LEGACY_HEADER = "# AUTO-GENERATED from master .env - DO NOT EDIT DIRECTLY"
_MASTER = "AUTOBOT_API_TIMEOUT=30\nAUTOBOT_DEBUG=true\n"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    script = tmp_path / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(_SCRIPT, script)
    for app in ("autobot-frontend", "autobot-slm-frontend"):
        (tmp_path / app / "src").mkdir(parents=True)
    (tmp_path / ".env").write_text(_MASTER, encoding="utf-8")
    return tmp_path


def _run(tree: Path, *args: str) -> subprocess.CompletedProcess:
    script = tree / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh"
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, timeout=60, check=False)


@pytest.mark.parametrize(
    "content,ok",
    [
        ("", True),  # no markers at all: a block is appended
        (f"A=1\n{_BEGIN}\nVITE_X=1\n{_END}\nB=2\n", True),  # one ordered pair
        (f"{_END}\nVITE_X=1\n{_BEGIN}\n", False),  # reversed order
        (f"{_BEGIN}\nVITE_X=1\n", False),  # begin without end
        (f"{_END}\n", False),  # end without begin
        (f"{_BEGIN}\n{_END}\n{_BEGIN}\n{_END}\n", False),  # two blocks
    ],
)
def test_marker_guard_accepts_ordered_and_refuses_the_rest(tree, content, ok):
    env = tree / "autobot-slm-frontend" / ".env"
    env.write_text(content, encoding="utf-8")
    result = _run(tree, "--force")
    assert (result.returncode == 0) is ok, result.stdout + result.stderr
    if not ok:
        assert env.read_text(encoding="utf-8") == content, "a malformed file must never be rewritten"
        assert not (tree / "autobot-frontend" / ".env").exists(), "nothing is written when any target is malformed"
    else:
        assert env.read_text(encoding="utf-8").count(_BEGIN) == 1


def test_legacy_generated_file_is_migrated_with_a_backup(tree):
    legacy = f"{_LEGACY_HEADER}\n# Generated: x\n\nVITE_BACKEND_HOST=stale\nVITE_API_TIMEOUT=1\nMY_HAND_EDIT=keep\n"
    env = tree / "autobot-slm-frontend" / ".env"
    env.write_text(legacy, encoding="utf-8")
    assert _run(tree, "--force").returncode == 0
    text = env.read_text(encoding="utf-8")
    assert "VITE_BACKEND_HOST=stale" not in text and "VITE_API_TIMEOUT=1" not in text
    assert "MY_HAND_EDIT=keep" in text and text.count(_BEGIN) == 1
    assert (tree / "autobot-slm-frontend" / ".env.pre-sync-env").read_text(encoding="utf-8") == legacy


def test_markerless_file_without_the_legacy_header_keeps_every_line(tree):
    """Contrast: only a file the old script wrote is migrated; hand-written content is appended after."""
    hand = "VITE_BACKEND_HOST=mine\nOTHER=1\n"
    env = tree / "autobot-slm-frontend" / ".env"
    env.write_text(hand, encoding="utf-8")
    assert _run(tree, "--force").returncode == 0
    assert env.read_text(encoding="utf-8").startswith(hand)
    assert not (tree / "autobot-slm-frontend" / ".env.pre-sync-env").exists()


def test_generation_write_failure_aborts_before_install(tree):
    """A block file that cannot be written (full disk) fails generate_blocks; the skip case still returns 0."""
    script = (tree / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh").read_text(encoding="utf-8")
    body = script.split("# Main Entry Point")[0]
    harness = f'set +e\n{body}\nMASTER_ENV="$1"\nMAIN_BLOCK="$2"\nSLM_BLOCK="$3"\ngenerate_blocks\necho rc=$?\n'
    full = subprocess.run(
        ["bash", "-c", harness, "x", str(tree / ".env"), "/dev/full", "/dev/null"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "rc=1" in full.stdout, full.stdout + full.stderr
    ok = subprocess.run(
        ["bash", "-c", harness, "x", str(tree / ".env"), "/dev/null", "/dev/null"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "rc=0" in ok.stdout, ok.stdout + ok.stderr


def test_unread_key_is_skipped_without_failing_and_read_keys_are_routed(tree):
    """An intentional skip (no app reads the key) is not a failure; a main-only key stays out of the SLM."""
    (tree / "autobot-frontend" / "src" / "a.ts").write_text("const k = 'VITE_ONLY_MAIN_READS'\n", encoding="utf-8")
    master = f"{_MASTER}VITE_NOBODY_READS=1\nVITE_ONLY_MAIN_READS=2\n"
    (tree / ".env").write_text(master, encoding="utf-8")
    result = _run(tree, "--force")
    assert result.returncode == 0, result.stdout + result.stderr
    main = (tree / "autobot-frontend" / ".env").read_text(encoding="utf-8")
    slm = (tree / "autobot-slm-frontend" / ".env").read_text(encoding="utf-8")
    assert "VITE_ONLY_MAIN_READS=2" in main and "VITE_ONLY_MAIN_READS" not in slm
    assert "VITE_NOBODY_READS" not in main + slm
    assert "Skipped VITE_NOBODY_READS" in result.stdout + result.stderr


def _run_with_unwritable_temp_files(tree: Path) -> subprocess.CompletedProcess:
    """Run sync_env with a zero file-size limit so every temp-file append fails (the disk-full case)."""
    import resource
    import signal

    def limit() -> None:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))

    script = tree / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh"
    return subprocess.run(
        ["bash", str(script), "--force"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        preexec_fn=limit,
    )


def test_sync_env_leaves_both_targets_untouched_when_generation_fails(tree):
    """A write failure while generating exits non-zero before install_blocks: targets keep their bytes, no backups."""
    before = f"A=1\n{_BEGIN}\nVITE_OLD=1\n{_END}\nB=2\n"
    for app in ("autobot-frontend", "autobot-slm-frontend"):
        (tree / app / ".env").write_text(before, encoding="utf-8")
    result = _run_with_unwritable_temp_files(tree)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "nothing installed" in result.stdout + result.stderr
    for app in ("autobot-frontend", "autobot-slm-frontend"):
        assert (tree / app / ".env").read_text(encoding="utf-8") == before
        assert not (tree / app / ".env.pre-sync-env").exists()


def _unmanaged_edit(tree: Path) -> None:
    """Append an unmanaged line to both targets, making them newer than the master by mtime."""
    for app in ("autobot-frontend", "autobot-slm-frontend"):
        with (tree / app / ".env").open("a", encoding="utf-8") as handle:
            handle.write("MY_HAND_EDIT=keep\n")


def test_unmanaged_edit_after_a_master_change_is_not_taken_for_a_sync(tree):
    """Master changes, then each target gets an unmanaged edit (newer mtime): the stale block is still detected."""
    assert _run(tree).returncode == 0
    assert _run(tree, "--check").returncode == 0
    (tree / ".env").write_text("AUTOBOT_API_TIMEOUT=99\nAUTOBOT_DEBUG=true\n", encoding="utf-8")
    _unmanaged_edit(tree)
    assert _run(tree, "--check").returncode == 1, "--check must report the block as generated from an older master"
    result = _run(tree)
    assert result.returncode == 0 and "up to date" not in result.stdout, result.stdout
    for app in ("autobot-frontend", "autobot-slm-frontend"):
        text = (tree / app / ".env").read_text(encoding="utf-8")
        assert "MY_HAND_EDIT=keep" in text
    assert "VITE_API_TIMEOUT=99" in (tree / "autobot-frontend" / ".env").read_text(encoding="utf-8")  # main-only key
    assert _run(tree, "--check").returncode == 0


def test_unchanged_master_with_an_unmanaged_edit_is_up_to_date(tree):
    """Contrast: the fingerprint matches, so an unmanaged edit alone triggers no regeneration."""
    assert _run(tree).returncode == 0
    _unmanaged_edit(tree)
    assert _run(tree, "--check").returncode == 0
    assert "up to date" in _run(tree).stdout


def test_the_legacy_backup_suffix_is_git_ignored():
    """The pre-sync-env backup copy holds the legacy contents; an ordinary ``git add -A`` must not pick it up."""
    ignored = subprocess.run(
        ["git", "-C", str(repo_root()), "check-ignore", "-q", "autobot-frontend/.env.pre-sync-env"], check=False
    )
    assert ignored.returncode == 0
