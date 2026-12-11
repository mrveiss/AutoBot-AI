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
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import services.slm_frontend_build as slm_frontend_build  # noqa: E402
from services.slm_frontend_build import (  # noqa: E402
    _publish_build,
    _remove_legacy_dist,
    publish_frontend_build,
)

_REAL_NGINX_DUMP = slm_frontend_build._nginx_config_dump  # captured before the autouse patch replaces it
_REAL_NGINX_RELOAD = slm_frontend_build._nginx_reload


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


@pytest.fixture(autouse=True)
def _nginx_serves_current(tmp_path):
    """Default: the enabled nginx configuration serves ``current`` (the staged layout, #15610)."""
    config = f"server {{ root {tmp_path}/autobot-slm-frontend/current; }}\n"
    with (
        patch.object(slm_frontend_build, "_nginx_config_dump", return_value=config) as dump,
        patch.object(slm_frontend_build, "_nginx_reload", return_value=True),
    ):
        yield dump


def _remove(root: Path, units: Path) -> None:
    with patch.object(slm_frontend_build, "_UNIT_DIR", units):
        _remove_legacy_dist(root)


def test_dist_is_removed_when_nothing_serves_rolls_back_to_or_probes_it(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (units / "unrelated.service").write_text("ExecStart=/bin/true\n", encoding="utf-8")

    _remove(root, units)

    assert not (root / "dist").exists()
    assert (root / "current" / "index.html").is_file(), "removal must never touch what is served"


def test_dist_survives_when_the_unit_directory_does_not_exist(tmp_path) -> None:
    """A missing or mistyped unit directory must not read as "no unit names it"."""
    root, units = _migrated(tmp_path)
    units.rmdir()

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_when_current_serves_an_empty_index(tmp_path) -> None:
    """``test -s`` parity with the shell and Ansible mirrors: a zero-byte index is not a served bundle."""
    root, units = _migrated(tmp_path)
    (root / "dist-bbb" / "index.html").write_text("", encoding="utf-8")

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_while_nginx_still_roots_at_it(tmp_path, _nginx_serves_current) -> None:
    """A publish that ran but failed before the site config was re-rendered (#15648)."""
    root, units = _migrated(tmp_path)
    _nginx_serves_current.return_value = f"server {{ root {root}/dist; }}\n"

    _remove(root, units)

    assert (root / "dist").is_dir()


@pytest.mark.parametrize("tail", [";", "/;", '";', "/index.html;"])
def test_dist_survives_for_every_spelling_of_the_dist_path_component(tmp_path, _nginx_serves_current, tail) -> None:
    root, units = _migrated(tmp_path)
    _nginx_serves_current.return_value = f"alias {root}/dist{tail}\n"

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_while_nginx_names_it_through_the_resolved_root(tmp_path, _nginx_serves_current) -> None:
    root, units = _migrated(tmp_path)
    link = tmp_path / "linked"
    link.symlink_to(root)
    _nginx_serves_current.return_value = f"root {link}/dist;\n"

    _remove(link, units)

    assert (root / "dist").is_dir()


def test_dist_survives_when_the_nginx_configuration_cannot_be_read(tmp_path, _nginx_serves_current) -> None:
    """No privilege, no nginx, or a failing ``nginx -T``: refusing is the safe outcome."""
    root, units = _migrated(tmp_path)
    _nginx_serves_current.return_value = None

    _remove(root, units)

    assert (root / "dist").is_dir()


@pytest.mark.parametrize(
    "config",
    ["root {root}/current;", "root {root}/dist-20260101T000000Z;", "root {root}/dist.previous;"],
)
def test_dist_is_removed_when_nginx_names_only_current_or_a_build_directory(
    tmp_path, _nginx_serves_current, config
) -> None:
    root, units = _migrated(tmp_path)
    _nginx_serves_current.return_value = config.format(root=root)

    _remove(root, units)

    assert not (root / "dist").exists()


def test_nginx_config_dump_is_none_when_nginx_exits_nonzero_or_cannot_run() -> None:
    failed = MagicMock(returncode=1, stdout="partial")
    with patch.object(slm_frontend_build.subprocess, "run", return_value=failed):
        assert _REAL_NGINX_DUMP() is None
    with patch.object(slm_frontend_build.subprocess, "run", side_effect=FileNotFoundError("sudo")):
        assert _REAL_NGINX_DUMP() is None
    ok = MagicMock(returncode=0, stdout="server {}")
    with patch.object(slm_frontend_build.subprocess, "run", return_value=ok):
        assert _REAL_NGINX_DUMP() == "server {}"


def test_nginx_reload_is_true_only_when_nginx_exits_zero() -> None:
    with patch.object(slm_frontend_build.subprocess, "run", return_value=MagicMock(returncode=0)) as run:
        assert _REAL_NGINX_RELOAD() is True
    assert run.call_args.args[0] == ["sudo", "-n", "nginx", "-s", "reload"]
    with patch.object(slm_frontend_build.subprocess, "run", return_value=MagicMock(returncode=1)):
        assert _REAL_NGINX_RELOAD() is False
    with patch.object(slm_frontend_build.subprocess, "run", side_effect=FileNotFoundError("sudo")):
        assert _REAL_NGINX_RELOAD() is False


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


def test_dist_survives_while_a_unit_drop_in_names_it(tmp_path) -> None:
    """A ``*.service.d/*.conf`` override can carry the probe, so it is read like the unit it overrides."""
    root, units = _migrated(tmp_path)
    (units / "slm-admin-ui.service").write_text("ExecStart=/bin/true\n", encoding="utf-8")
    (units / "slm-admin-ui.service.d").mkdir()
    (units / "slm-admin-ui.service.d" / "override.conf").write_text(
        f"ExecStartPre=/bin/sh -c 'test -f {root}/dist/index.html'\n", encoding="utf-8"
    )

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_is_removed_when_a_drop_in_names_only_current(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (units / "slm-admin-ui.service.d").mkdir()
    drop_in = units / "slm-admin-ui.service.d" / "override.conf"
    drop_in.write_text(f"Environment=ROOT={root}/current\n", encoding="utf-8")

    _remove(root, units)

    assert not (root / "dist").exists()


def test_dist_survives_when_the_unit_directory_cannot_be_listed(tmp_path) -> None:
    """A directory that can be stat'ed but not listed must not read as 'no unit names dist'."""
    root, units = _migrated(tmp_path)
    (units / "unrelated.service").write_text("ExecStart=/bin/true\n", encoding="utf-8")

    with patch.object(os, "listdir", side_effect=PermissionError("denied")):
        _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_when_nginx_does_not_reload(tmp_path) -> None:
    """The config check reads the disc; without a successful reload the workers may still root at dist/."""
    root, units = _migrated(tmp_path)

    with patch.object(slm_frontend_build, "_nginx_reload", return_value=False):
        _remove(root, units)

    assert (root / "dist").is_dir()


def test_dist_survives_when_current_index_html_is_a_directory(tmp_path) -> None:
    root, units = _migrated(tmp_path)
    (root / "dist-bbb" / "index.html").unlink()
    (root / "dist-bbb" / "index.html").mkdir()
    (root / "dist-bbb" / "index.html" / "x").write_text("x", encoding="utf-8")

    _remove(root, units)

    assert (root / "dist").is_dir()


def test_a_previous_that_cannot_be_replaced_leaves_the_published_bundle_published(tmp_path, caplog) -> None:
    """``current`` has flipped: the publish is reported as done, and the stale rollback pointer is logged."""
    root, units = _migrated(tmp_path)
    (root / "previous").unlink()
    (root / "previous").mkdir()
    _bundle(root, "dist-ccc")

    with patch.object(slm_frontend_build, "_UNIT_DIR", units), caplog.at_level(logging.ERROR):
        assert _run(_publish_build(str(root), "ccc")) is True

    assert os.readlink(root / "current") == "dist-ccc"
    assert any("was not updated" in r.getMessage() for r in caplog.records)
