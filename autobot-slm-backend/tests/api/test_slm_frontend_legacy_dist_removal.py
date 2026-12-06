# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The staged publish removes the pre-#15610 ``dist/`` once nothing serves, rolls back to or probes it (#15648).

Nothing removed it: the pruner matches ``dist-*`` only, so ``dist/`` outlived every publish. It is build
output the publisher owns, removed only in the state where ``current`` and ``previous`` are both symlinks
resolving elsewhere, ``dist`` is a real directory, and no installed unit still names
``<root>/dist/index.html``. A failed removal only warns -- the flip has already happened.

The same publish serves the drift resolve's rebuild (``publish_frontend_build``, #15889), covered at the end.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import services.slm_frontend_build as slm_frontend_build  # noqa: E402
from services.slm_frontend_build import (  # noqa: E402
    _publish_build,
    _remove_legacy_dist,
    publish_frontend_build,
)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _bundle(root: Path, name: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "index.html").write_text(name, encoding="utf-8")


def _migrated(tmp_path: Path) -> tuple[Path, Path]:
    """A node past its first publish under the new layout, still carrying the legacy dist/ and no units."""
    root = tmp_path / "autobot-slm-frontend"
    units = tmp_path / "units"
    units.mkdir()
    _bundle(root, "dist-aaa")
    _bundle(root, "dist-bbb")
    _bundle(root, "dist")
    (root / "current").symlink_to("dist-bbb")
    (root / "previous").symlink_to("dist-aaa")
    return root, units


def _remove(root: Path, units: Path) -> None:
    with patch.object(slm_frontend_build, "_UNIT_DIR", units):
        _remove_legacy_dist(root)


def test_dist_is_removed_when_nothing_serves_rolls_back_to_or_probes_it(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (units / "unrelated.service").write_text("ExecStart=/bin/true\n", encoding="utf-8")

    _remove(root, units)

    assert not (root / "dist").exists()
    assert (root / "current" / "index.html").is_file(), "removal must never touch what is served"


def test_dist_is_removed_when_there_is_no_unit_directory(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    units.rmdir()

    _remove(root, units)

    assert not (root / "dist").exists()


def test_dist_survives_while_previous_resolves_to_it(tmp_path) -> None:
    """The first publish after migration: `previous` is the adopted dist/, the rollback target."""
    root, units = _migrated(tmp_path)
    (root / "previous").unlink()
    (root / "previous").symlink_to("dist")

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_while_current_resolves_to_it(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (root / "current").unlink()
    (root / "current").symlink_to("dist")

    _remove(root, units)

    assert (root / "dist" / "index.html").is_file()


def test_dist_survives_while_current_resolves_inside_it(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    _bundle(root / "dist", "nested")
    (root / "current").unlink()
    (root / "current").symlink_to("dist/nested")

    _remove(root, units)

    assert (root / "dist" / "nested" / "index.html").is_file()


def test_dist_survives_while_an_installed_unit_still_names_it(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (units / "slm-admin-ui.service").write_text(
        f"ExecStart=/bin/sh -c 'test -f {root}/dist/index.html'\n", encoding="utf-8"
    )

    _remove(root, units)

    assert (root / "dist").is_dir(), "a unit probing dist/index.html would fail at its next start"


def test_dist_survives_when_a_unit_cannot_be_read(tmp_path) -> None:
    """A removal that cannot be proven safe is refused."""
    root, units = _migrated(tmp_path)
    (units / "slm-admin-ui.service").write_text("x", encoding="utf-8")

    with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
        _remove(root, units)

    assert (root / "dist").is_dir()


def test_a_dist_symlink_is_left_alone(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    real = root / "dist"
    real.rename(root / "dist-ccc")
    real.symlink_to("dist-ccc")

    _remove(root, units)

    assert real.is_symlink() and (root / "dist-ccc").is_dir()


def test_dist_survives_before_previous_exists(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (root / "previous").unlink()

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_when_current_serves_no_index(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (root / "dist-bbb" / "index.html").unlink()

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_a_removal_error_warns_and_does_not_raise(tmp_path, caplog) -> None:
    root, units = _migrated(tmp_path)
    caplog.set_level(logging.WARNING, logger="services.slm_frontend_build")

    with patch.object(slm_frontend_build.shutil, "rmtree", side_effect=OSError("busy")):
        _remove(root, units)

    assert any("could not remove legacy dist" in r.getMessage() for r in caplog.records)
    assert (root / "dist").is_dir()


def test_a_removal_error_does_not_fail_a_publish_that_has_flipped(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    _bundle(root, "dist-ccc")

    with (
        patch.object(slm_frontend_build, "_UNIT_DIR", units),
        patch.object(slm_frontend_build.shutil, "rmtree", side_effect=OSError("busy")),
    ):
        assert _run(_publish_build(str(root), "ccc")) is True

    assert (root / "current" / "index.html").read_text(encoding="utf-8") == "dist-ccc"


def test_the_publish_removes_dist_after_the_second_flip(tmp_path) -> None:
    """End to end: first flip leaves previous -> dist (kept), the second retires it."""
    root = tmp_path / "autobot-slm-frontend"
    units = tmp_path / "units"
    units.mkdir()
    _bundle(root, "dist")
    (root / "current").symlink_to("dist")
    _bundle(root, "dist-aaa")
    _bundle(root, "dist-bbb")

    with patch.object(slm_frontend_build, "_UNIT_DIR", units):
        assert _run(_publish_build(str(root), "aaa")) is True
        assert (root / "dist").is_dir(), "previous -> dist after the first publish"
        assert _run(_publish_build(str(root), "bbb")) is True

    assert not (root / "dist").exists()
    assert (root / "current" / "index.html").read_text(encoding="utf-8") == "dist-bbb"


def test_publish_frontend_build_runs_the_given_script_into_its_own_directory(tmp_path) -> None:
    """The drift resolve's rebuild: the named script, built into dist-<id>/, published by the flip (#15889)."""
    root = tmp_path / "autobot-frontend"
    root.mkdir()
    seen: list[tuple] = []

    async def _fake_exec(*cmd, **kw):
        seen.append(cmd)
        out_dir = cmd[cmd.index("--outDir") + 1]
        (root / out_dir).mkdir()
        (root / out_dir / "index.html").write_text("BUILT", encoding="utf-8")  # noqa: async_blocking_io
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
        assert _run(publish_frontend_build(str(root), "build", 5.0)) is True

    assert seen[0][:4] == ("npm", "run", "build", "--")
    assert (root / "current" / "index.html").read_text(encoding="utf-8") == "BUILT"
    assert not (root / "dist").exists(), "the build must not write the unserved default dist/"


def test_publish_frontend_build_leaves_current_alone_when_the_build_fails(tmp_path) -> None:
    root = tmp_path / "autobot-frontend"
    _bundle(root, "dist-old")
    (root / "current").symlink_to("dist-old")

    async def _fake_exec(*cmd, **kw):
        proc = MagicMock()
        proc.returncode = 1
        proc.communicate = AsyncMock(return_value=(b"boom", b""))
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
        assert _run(publish_frontend_build(str(root), "build")) is False

    assert (root / "current" / "index.html").read_text(encoding="utf-8") == "dist-old"
