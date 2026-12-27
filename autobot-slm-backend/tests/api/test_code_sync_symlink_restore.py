# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for the autobot_shared symlink-restore step (#10912).

The builtin code-sync drift/resolve rsyncs with --delete, which removes the
autobot_shared symlink inside each Python backend component dir because the
symlink is not present in the code_source tree. Without the symlink the
restarted process dies with ModuleNotFoundError.

_ensure_autobot_shared_symlink() recreates the symlink after rsync and before
the service restart.  _run_post_sync_steps() calls it at the right points:
  - for pip backend components: after pip install, before service restart
  - for autobot_shared: before restarting all dependent services

The base directory is config-derived via _get_deploy_base() (AUTOBOT_BASE_DIR /
PathConfig), so tests patch that function to a tmp_path to prove no /opt/autobot
path is ever hardcoded.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

# ---------------------------------------------------------------------------
# #12572: import api.code_sync via the shared helper.  On the dev host / under
# the stubbed conftests models.schemas is a MagicMock, which makes FastAPI's
# response_model validation fail at router-decoration time.  The helper installs
# minimal real BaseModel stand-ins for the import only, then restores the
# original models entries so they never leak into later-collected directories
# (#11794).  It keys the decision on models.schemas — not the models parent,
# which tests/services/conftest.py turns into a real hollow package (the root
# cause of the order-dependent collection errors, #12572).
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

import_code_sync()

import asyncio  # noqa: E402

from api.code_sync import (  # noqa: E402
    _BACKEND_COMPONENTS,
    _COMPONENT_PIP_PATHS,
    _ensure_autobot_shared_symlink,
    _get_deploy_base,
    _run_post_sync_steps,
)

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _run(coro):
    # A dedicated loop per call — resilient when a prior test (e.g. anything in
    # tests/services) has closed or cleared the main-thread event loop, which
    # makes the deprecated asyncio.get_event_loop() raise "no current event
    # loop" under Python 3.10 (#12572).
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# _BACKEND_COMPONENTS covers exactly the pip-backend components
# ---------------------------------------------------------------------------


def test_backend_components_match_pip_paths() -> None:
    """_BACKEND_COMPONENTS must equal the pip-backend set so no component is missed."""
    assert _BACKEND_COMPONENTS == frozenset(_COMPONENT_PIP_PATHS.keys())


def test_backend_components_are_pip_backends() -> None:
    assert "autobot-backend" in _BACKEND_COMPONENTS
    assert "autobot-slm-backend" in _BACKEND_COMPONENTS


# ---------------------------------------------------------------------------
# _get_deploy_base — config-derived, not hardcoded
# ---------------------------------------------------------------------------


def test_get_deploy_base_honours_env_var(monkeypatch, tmp_path) -> None:
    """AUTOBOT_BASE_DIR env var (via PathConfig) is respected — not the /opt/autobot default."""
    monkeypatch.setenv("AUTOBOT_BASE_DIR", str(tmp_path))
    # Force ssot_config to be unavailable so we test the os.environ fallback path.
    import sys as _sys

    saved = _sys.modules.pop("autobot_shared.ssot_config", None)
    try:
        result = _get_deploy_base()
    finally:
        if saved is not None:
            _sys.modules["autobot_shared.ssot_config"] = saved
    assert result == tmp_path
    assert str(result) != "/opt/autobot"


def test_get_deploy_base_falls_back_to_the_fleet_root_when_no_root_is_determinable(monkeypatch) -> None:
    """#18094 review: with ssot_config unavailable AND project_root() raising, answer the fleet layout."""
    import autobot_shared.paths as paths_mod
    from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

    def _undeterminable():
        raise paths_mod.ProjectRootUndeterminable("no root here")

    monkeypatch.delenv("AUTOBOT_BASE_DIR", raising=False)
    monkeypatch.setitem(sys.modules, "autobot_shared.ssot_config", None)  # import -> ImportError
    monkeypatch.setattr(paths_mod, "project_root", _undeterminable)

    assert _get_deploy_base() == Path(FLEET_INSTALL_ROOT)


def _shared_first_rsyncs(monkeypatch, component: str) -> list:
    """Run the autobot_shared-first helper for *component*; return the components it rsynced."""
    import api.code_sync as cs

    calls: list = []

    async def _fake_rsync(source_root, comp, excludes, **kwargs):
        calls.append(comp)
        return True, ""

    monkeypatch.setattr(cs, "get_default_source_dir", lambda comp: f"/src/{comp}")
    monkeypatch.setattr(cs, "get_release_component_dir", lambda comp: f"/dst/{comp}")
    monkeypatch.setattr(cs, "_rsync_component_local", _fake_rsync)
    ok, _msg, _blocked = _run(cs._ensure_autobot_shared_synced(component, force=True))
    assert ok
    return calls


def test_shared_first_runs_ahead_of_the_slm_agent(monkeypatch) -> None:
    """#18094 review: the agent imports autobot_shared, so a code-only agent resolve must sync it first."""
    assert _shared_first_rsyncs(monkeypatch, "autobot-slm-agent") == ["autobot_shared"]


def test_shared_first_runs_ahead_of_the_browser_worker(monkeypatch) -> None:
    """#16562: the worker runs its egress proxy from autobot_shared, so a resolve must sync it first."""
    assert _shared_first_rsyncs(monkeypatch, "autobot-browser-worker") == ["autobot_shared"]


def test_shared_first_skips_a_component_that_does_not_import_it(monkeypatch) -> None:
    assert _shared_first_rsyncs(monkeypatch, "autobot-frontend") == []


# ---------------------------------------------------------------------------
# _ensure_autobot_shared_symlink — filesystem-level behaviour
# All tests patch _get_deploy_base to prove the symlink base is config-driven.
# ---------------------------------------------------------------------------


def test_symlink_created_when_missing(tmp_path) -> None:
    """Symlink is created under the config-derived base (not a hardcoded /opt/autobot)."""
    from unittest.mock import patch

    shared_target = tmp_path / "autobot_shared"
    shared_target.mkdir()
    component = "autobot-backend"
    (tmp_path / component).mkdir()
    link_path = tmp_path / component / "autobot_shared"

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink(component, steps))

    assert link_path.is_symlink()
    assert link_path.resolve() == shared_target.resolve()
    assert any("restored" in s for s in steps)


def test_symlink_created_under_non_default_base(tmp_path) -> None:
    """Symlink is created under an arbitrary non-/opt/autobot base — proves no hardcoding."""
    from unittest.mock import patch

    custom_base = tmp_path / "srv" / "autobot"
    custom_base.mkdir(parents=True)
    shared_target = custom_base / "autobot_shared"
    shared_target.mkdir()
    component = "autobot-backend"
    (custom_base / component).mkdir()
    link_path = custom_base / component / "autobot_shared"

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=custom_base):
        _run(_ensure_autobot_shared_symlink(component, steps))

    assert link_path.is_symlink(), f"symlink not created under custom base {custom_base}"
    assert link_path.resolve() == shared_target.resolve()
    assert any("restored" in s for s in steps)
    # Confirm the link lives under the custom base, never /opt/autobot
    assert str(link_path).startswith(str(custom_base))


def test_symlink_replaced_when_wrong_target(tmp_path) -> None:
    """A symlink pointing at the wrong target is replaced."""
    from unittest.mock import patch

    shared_target = tmp_path / "autobot_shared"
    shared_target.mkdir()
    component = "autobot-slm-backend"
    comp_dir = tmp_path / component
    comp_dir.mkdir()
    wrong_dir = tmp_path / "wrong"
    wrong_dir.mkdir()
    link_path = comp_dir / "autobot_shared"
    link_path.symlink_to(wrong_dir)

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink(component, steps))

    assert link_path.is_symlink()
    assert link_path.resolve() == shared_target.resolve()
    assert any("restored" in s for s in steps)


def test_symlink_written_at_the_realpath_of_a_symlinked_component_dir(tmp_path) -> None:
    """CodeQL review (#16713): the sink must use realpath(base/component)/"autobot_shared",
    never a value derived from the tainted link_path itself -- otherwise a component
    directory reached through a symlink writes to the wrong place, or the containment
    check's own value diverges from what the sink actually touches."""
    from unittest.mock import patch

    shared_target = tmp_path / "autobot_shared"
    shared_target.mkdir()
    component = "autobot-backend"
    real_comp_dir = tmp_path / "real-component-location"
    real_comp_dir.mkdir()
    (tmp_path / component).symlink_to(real_comp_dir)

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink(component, steps))

    written = real_comp_dir / "autobot_shared"
    assert written.is_symlink(), f"expected the symlink at the realpath'd location {written}"
    assert written.resolve() == shared_target.resolve()
    assert any("restored" in s for s in steps)


def test_symlink_noop_when_already_correct(tmp_path) -> None:
    """No-op (step says 'already correct') when the symlink is already correct."""
    from unittest.mock import patch

    shared_target = tmp_path / "autobot_shared"
    shared_target.mkdir()
    component = "autobot-backend"
    comp_dir = tmp_path / component
    comp_dir.mkdir()
    link_path = comp_dir / "autobot_shared"
    link_path.symlink_to(shared_target)

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink(component, steps))

    assert link_path.is_symlink()
    assert any("already correct" in s for s in steps)


def test_skipped_for_non_backend_component(tmp_path) -> None:
    """Helper is a no-op for non-pip-backend components."""
    from unittest.mock import patch

    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink("autobot-slm-frontend", steps))
    assert steps == []


def test_skipped_when_shared_target_missing(tmp_path) -> None:
    """If <base>/autobot_shared doesn't exist, helper skips gracefully."""
    from unittest.mock import patch

    component = "autobot-backend"
    (tmp_path / component).mkdir()
    steps: list = []
    with patch("api.code_sync._get_deploy_base", return_value=tmp_path):
        _run(_ensure_autobot_shared_symlink(component, steps))
    assert any("not found" in s for s in steps)


def test_symlink_refuses_traversal_before_filesystem_access(tmp_path) -> None:
    """A component value escaping the deploy base is refused (CodeQL
    py/path-injection, #16713) before any filesystem call is made — even if
    it somehow bypassed the _BACKEND_COMPONENTS membership check upstream."""
    from unittest.mock import patch

    shared_target = tmp_path / "autobot_shared"
    shared_target.mkdir()
    malicious = "../../etc"

    steps: list = []
    with (
        patch("api.code_sync._get_deploy_base", return_value=tmp_path),
        patch("api.code_sync._BACKEND_COMPONENTS", frozenset({malicious})),
        patch("pathlib.Path.unlink") as mock_unlink,
        patch("pathlib.Path.symlink_to") as mock_symlink_to,
    ):
        _run(_ensure_autobot_shared_symlink(malicious, steps))

    mock_unlink.assert_not_called()
    mock_symlink_to.assert_not_called()
    assert any("refusing" in s for s in steps), steps


# ---------------------------------------------------------------------------
# _run_post_sync_steps — pip backend path calls symlink restore before restart
# ---------------------------------------------------------------------------


def test_pip_backend_emits_symlink_step(tmp_path) -> None:
    """Symlink step is emitted for pip backend components via _run_post_sync_steps."""
    from unittest.mock import patch

    for component in ("autobot-backend", "autobot-slm-backend"):
        shared_target = tmp_path / "autobot_shared"
        shared_target.mkdir(exist_ok=True)
        (tmp_path / component).mkdir(exist_ok=True)

        steps_collected: list[str] = []

        async def _fake_ensure(comp: str, steps: list) -> None:
            steps.append(f"symlink-called:{comp}")

        with (
            patch("api.code_sync._get_deploy_base", return_value=tmp_path),
            patch("api.code_sync._ensure_autobot_shared_symlink", side_effect=_fake_ensure),
            patch("api.code_sync._compute_deps_changed", AsyncMock(return_value=False)),
            # #13312: _snapshot_component rsyncs the LIVE deployed dir into the
            # snapshot base — a real subprocess writing outside the test tree.
            patch("api.code_sync._snapshot_component", AsyncMock(return_value=None)),
            # _install_pip_deps_for_component now returns bool (#11322)
            patch("api.code_sync._install_pip_deps_for_component", AsyncMock(return_value=True)),
            patch("api.code_sync._deploy_constraints_dir", AsyncMock()),
            patch("api.code_sync._deploy_repo_root_requirements", AsyncMock()),
            # #13312: unmocked this would shell out to `sudo ansible-playbook`
            # when the target interpreter is off PATH.  Under the stubs the
            # playbook path resolves through a mocked repo root so .exists() is
            # False and it short-circuits — this is defence in depth against a
            # run with a real SLM_REPO_PATH, not a live invocation today.
            patch("api.code_sync._ensure_target_python_installed", AsyncMock()),
            patch("api.code_sync._ensure_venv_python", AsyncMock(return_value=False)),
            patch("api.code_sync._run_alembic_migrations", AsyncMock(return_value=True)),
            patch("api.code_sync._restart_component_services", AsyncMock()),
            # restart=True runs the post-restart health poll; without this mock it
            # makes real httpx polls until the deadline — ~3 min of dead wait that
            # reads as a hang (#11467, same class as #11462).
            patch("api.code_sync._wait_component_healthy", AsyncMock(return_value=True)),
            patch("api.code_sync._rollback_component", AsyncMock()),
        ):
            _, steps, _ = _run(_run_post_sync_steps(component, f"/src/{component}", f"/opt/autobot/{component}"))
            steps_collected.extend(steps)

        assert any(
            f"symlink-called:{component}" in s for s in steps_collected
        ), f"No symlink call for {component}: {steps_collected}"


# ---------------------------------------------------------------------------
# _run_post_sync_steps — autobot_shared path restores BOTH backends' symlinks
# ---------------------------------------------------------------------------


def test_autobot_shared_component_restores_both_backends(tmp_path) -> None:
    """When syncing autobot_shared, _ensure_autobot_shared_symlink called for each backend."""
    from unittest.mock import patch

    called_for: list[str] = []

    async def _fake_ensure(component: str, steps: list) -> None:
        called_for.append(component)

    with (
        patch("api.code_sync._get_deploy_base", return_value=tmp_path),
        patch("api.code_sync._ensure_autobot_shared_symlink", side_effect=_fake_ensure),
        patch("api.code_sync._restart_component_services", AsyncMock()),
        patch("api.code_sync._compute_deps_changed", AsyncMock(return_value=False)),
        # #13312: the autobot_shared branch fans out through
        # _restart_dependents_with_health, which health-polls EVERY dependent
        # that has a health URL.  Unmocked that is ~180s of real httpx traffic
        # per dependent; _is_systemd_unit_failed likewise spawns a real
        # systemctl for the dependents that have none, and _snapshot_component
        # rsyncs the live deployed dir.  This test asserts the symlink fan-out
        # only.
        patch("api.code_sync._snapshot_component", AsyncMock(return_value=None)),
        patch("api.code_sync._wait_component_healthy", AsyncMock(return_value=True)),
        patch("api.code_sync._is_systemd_unit_failed", AsyncMock(return_value=False)),
        patch("api.code_sync._rollback_component", AsyncMock()),
    ):
        _run(
            _run_post_sync_steps(
                "autobot_shared",
                "/src/autobot_shared",
                "/opt/autobot/autobot_shared",
            )
        )

    assert set(called_for) == _BACKEND_COMPONENTS, f"Expected symlinks for {_BACKEND_COMPONENTS}, got {set(called_for)}"
